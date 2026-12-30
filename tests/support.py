import shutil
import uuid
from pathlib import Path


BASE_DIR = Path(__file__).resolve().parent.parent
TEMP_ROOT = BASE_DIR / "tests" / "_tmp"


class TempDirMixin:
    """Create test temp folders inside the workspace.

    This avoids relying on the system temp directory, which is not always
    writable in sandboxed or locked-down Windows environments.
    """

    def make_temp_dir(self) -> Path:
        TEMP_ROOT.mkdir(parents=True, exist_ok=True)
        # ``tempfile`` creates owner-only directories on some Windows Python
        # builds, which cannot then be written to by a sandboxed child process.
        # A normal directory under the project inherits the workspace permissions.
        path = TEMP_ROOT / f"case-{uuid.uuid4().hex[:12]}"
        path.mkdir()
        self.addCleanup(shutil.rmtree, path, ignore_errors=True)
        return path
