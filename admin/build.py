"""Build the admin console into app/static/admin during a Vercel deployment.

Vercel runs this after installing the Python dependencies (`[tool.vercel.scripts] build` in pyproject.toml).
It needs Node and npm on the build machine. Without them it keeps an already built copy if there is one (see
docs/DEPLOY.md, "Admin console on Vercel"), and otherwise deploys the API without the console: /admin then
answers "Admin console is not built" and the app is unaffected.

    python admin/build.py
"""

import os
import shutil
import subprocess
import sys
from pathlib import Path

ADMIN = Path(__file__).resolve().parent
BUILT = ADMIN.parent / "app" / "static" / "admin" / "index.html"


def run(*command: str) -> None:
    print("$", " ".join(command), flush=True)
    subprocess.run(command, cwd=ADMIN, check=True)  # noqa: S603 - fixed commands, no user input


def main() -> int:
    npm = shutil.which("npm")
    if npm is None:
        if BUILT.is_file():
            print("npm isn't available here; using the admin console already built in app/static/admin.")
        else:
            print("WARNING: npm isn't available, so the admin console wasn't built. /admin will say so.")
        return 0
    node = shutil.which("node")
    if node:
        run(node, "--version")
    run(npm, "ci", "--no-audit", "--no-fund")
    run(npm, "run", "build")
    if os.environ.get("VERCEL"):
        # Only the built files belong in the function bundle, not 100+ MB of build tools.
        shutil.rmtree(ADMIN / "node_modules", ignore_errors=True)
    print(f"Admin console built: {BUILT.parent}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
