/*
 * Publish Bash Readline's editing buffer so the Linux reaper can distinguish
 * "kernel TTY queue empty" from "user typed but did not submit".
 *
 * Loaded only into the managed Bash process with LD_PRELOAD.  Readline calls
 * select/read while it waits for and consumes keys; sampling there is the
 * smallest reliable observation point and does not touch key bindings or
 * inject input.
 *
 * State format: "3 <pid> <starttime> <length> <point> <dirty>\n"
 *   starttime binds the state to one Linux task identity, and dirty=1 means
 *   read() consumed bytes that Readline has not processed yet.
 */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/select.h>
#include <time.h>
#include <unistd.h>

static const char *state_path;
static char **line_buffer_symbol;
static int *point_symbol;
static int last_length = -1;
static int last_point = -1;
static int last_dirty = -1;
static long shell_pid;
static unsigned long long shell_start;
static int (*real_select)(int, fd_set *, fd_set *, fd_set *, struct timeval *);
static int (*real_pselect)(int, fd_set *, fd_set *, fd_set *,
                           const struct timespec *, const sigset_t *);
static int (*real_poll)(struct pollfd *, nfds_t, int);
static int (*real_ppoll)(struct pollfd *, nfds_t, const struct timespec *,
                         const sigset_t *);
static ssize_t (*real_read)(int, void *, size_t);

static void resolve(void) {
    if (!line_buffer_symbol) {
        line_buffer_symbol = (char **)dlsym(RTLD_DEFAULT, "rl_line_buffer");
        point_symbol = (int *)dlsym(RTLD_DEFAULT, "rl_point");
        if (!line_buffer_symbol || !point_symbol) {
            line_buffer_symbol = NULL;
            point_symbol = NULL;
        }
    }
}

static void self_identity(void) {
    char buffer[4096];
    char *end;
    char *cursor;
    FILE *stream;
    size_t size;
    int field;
    shell_pid = (long)getpid();
    shell_start = 0;
    stream = fopen("/proc/self/stat", "r");
    if (!stream) return;
    size = fread(buffer, 1, sizeof buffer - 1, stream);
    fclose(stream);
    buffer[size] = '\0';
    end = strrchr(buffer, ')');
    if (!end) return;
    cursor = end + 1;
    /* The first field after ')' is state; starttime is the twentieth. */
    for (field = 0; field < 19; field++) {
        while (*cursor == ' ') cursor++;
        while (*cursor && *cursor != ' ') cursor++;
    }
    while (*cursor == ' ') cursor++;
    if (*cursor) shell_start = strtoull(cursor, NULL, 10);
}

static void reset_cache(void) {
    last_length = -1;
    last_point = -1;
    last_dirty = -1;
}

static int invalidate(void) {
    reset_cache();
    if (!state_path || !*state_path) return 1;
    if (unlink(state_path) == 0 || errno == ENOENT) return 1;
    return 0;
}

static void backoff(void) {
    struct timespec delay = {0, 30000000};
    while (nanosleep(&delay, &delay) != 0 && errno == EINTR) {
    }
}

static int publish(int length, int point, int dirty) {
    char temporary[4096];
    char value[128];
    int fd;
    int size;
    if (!state_path || !*state_path || !shell_start) return invalidate();
    if (length == last_length && point == last_point && dirty == last_dirty
            && state_path && access(state_path, F_OK) == 0)
        return 1;
    snprintf(temporary, sizeof temporary, "%s.%ld", state_path, (long)getpid());
    size = snprintf(value, sizeof value, "3 %ld %llu %d %d %d\n",
                    shell_pid, shell_start, length, point, dirty);
    fd = open(temporary, O_WRONLY | O_CREAT | O_TRUNC, 0600);
    if (fd < 0) return invalidate();
    if (write(fd, value, (size_t)size) != size) {
        close(fd);
        unlink(temporary);
        return invalidate();
    }
    close(fd);
    if (rename(temporary, state_path) != 0) {
        unlink(temporary);
        return invalidate();
    }
    /* Only trust the cached state after the rename made it visible. */
    last_length = length;
    last_point = point;
    last_dirty = dirty;
    return 1;
}

static int observe(int dirty) {
    int length;
    resolve();
    if (!line_buffer_symbol || !point_symbol) return invalidate();
    length = *line_buffer_symbol ? (int)strlen(*line_buffer_symbol) : 0;
    return publish(length, *point_symbol, dirty);
}

__attribute__((constructor)) static void initialize(void) {
    const char *value = getenv("RENORM_READLINE_STATE");
    state_path = value ? strdup(value) : NULL;
    self_identity();
    real_select = dlsym(RTLD_NEXT, "select");
    real_pselect = dlsym(RTLD_NEXT, "pselect");
    real_poll = dlsym(RTLD_NEXT, "poll");
    real_ppoll = dlsym(RTLD_NEXT, "ppoll");
    real_read = dlsym(RTLD_NEXT, "read");
}

static int polls_stdin(struct pollfd *fds, nfds_t count) {
    nfds_t index;
    for (index = 0; index < count; index++)
        if (fds[index].fd == STDIN_FILENO) return 1;
    return 0;
}

int select(int nfds, fd_set *readfds, fd_set *writefds, fd_set *errorfds,
           struct timeval *timeout) {
    if (readfds && FD_ISSET(STDIN_FILENO, readfds)) observe(0);
    return real_select(nfds, readfds, writefds, errorfds, timeout);
}

int pselect(int nfds, fd_set *readfds, fd_set *writefds, fd_set *errorfds,
            const struct timespec *timeout, const sigset_t *sigmask) {
    if (readfds && FD_ISSET(STDIN_FILENO, readfds)) observe(0);
    return real_pselect(nfds, readfds, writefds, errorfds, timeout, sigmask);
}

int poll(struct pollfd *fds, nfds_t count, int timeout) {
    if (polls_stdin(fds, count)) observe(0);
    return real_poll(fds, count, timeout);
}

int ppoll(struct pollfd *fds, nfds_t count, const struct timespec *timeout,
          const sigset_t *sigmask) {
    if (polls_stdin(fds, count)) observe(0);
    return real_ppoll(fds, count, timeout, sigmask);
}

ssize_t read(int fd, void *buffer, size_t count) {
    /* Fail closed: do not consume unsubmitted input unless the dirty state was
     * published, or any previous clean state was invalidated. */
    if (fd == STDIN_FILENO && !observe(1)) {
        backoff();
        errno = EAGAIN;
        return -1;
    }
    return real_read(fd, buffer, count);
}
