"""Verified target entry point. Run with isolated Python and no bytecode writes."""

import json
from pathlib import Path
import subprocess
import sys


def run(app, source, request):
    """Use the target's modules, with the recorded installation as the old root."""
    import renorm_deployment as deployment
    import renorm_install as installer
    import renorm_maintenance as maintenance
    import renorm_managed as managed
    import renorm_manager as manager
    from types import SimpleNamespace

    mode = request["mode"]
    if mode not in ("review", "apply", "cli"):
        raise RuntimeError("Unknown upgrade operation")
    expected = request.get("expect")
    if mode == "apply" and not deployment.digest(expected):
        raise RuntimeError("Missing reviewed upgrade plan")
    active = managed.version_path(app, request["active"])
    options = SimpleNamespace(archives=request["archives"], dry_run=request["dry_run"],
                              yes=request["yes"])
    with managed.using_root(app, active):
        metadata = managed.upgrade_target(source, request["target"])
        if mode == "review" or options.dry_run:
            if installer.transaction_pending(app):
                raise RuntimeError("An interrupted installation transaction needs recovery before a new plan")
            if mode == "review":
                plan = managed.upgrade_locked(app, source, metadata, options, maintenance,
                                              review=True)
                return dict(kind="upgrade", digest=installer.plan_fingerprint(plan),
                            lines=manager.operation_review_lines(plan),
                            blockers=manager.operation_problems(plan))
            return managed.upgrade_locked(app, source, metadata, options, maintenance)
        with maintenance.locked(app, expected_root=active):
            return managed.upgrade_locked(app, source, metadata, options, maintenance,
                                          expected=expected)


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import renorm_app as app
    import renorm_manager as manager

    try:
        result = run(app, app.ROOT, json.loads(sys.argv[1]))
        if isinstance(result, dict):
            print(json.dumps(result))
        else:
            sys.exit(result)
    except manager.PlanChanged as error:
        print(error, file=sys.stderr)
        sys.exit(manager.PLAN_CHANGED)
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
        print(f"Upgrade failed: {error}", file=sys.stderr)
        sys.exit(1)
