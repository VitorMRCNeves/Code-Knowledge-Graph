import json
import logging
import subprocess
from pathlib import Path

log = logging.getLogger(__name__)


class GitDiffWatcher:
    """
    Tracks which Python files have changed since the last index run.
    Uses git to detect changes — no LLM cost for unchanged files.
    """

    def __init__(self, repo_path: str, data_path: str):
        self.repo_path = Path(repo_path)
        self.state_file = Path(data_path) / "state" / "last_commit.json"
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        log.info(f"GitDiffWatcher initialized with repo_path: {self.repo_path}")

    def get_changed_files(self) -> dict[str, list[str]]:
        """
        Returns:
            {
                "added":    [...],
                "modified": [...],
                "deleted":  [...],
            }
        All paths are relative to repo root.
        """
        log.info("Getting changed files...")
        last_commit = self._load_last_commit()
        current_commit = self._get_current_commit()

        log.info(f"Last indexed commit: {last_commit or 'None (first run)'}")
        log.info(f"Current commit: {current_commit or 'None (not a git repo or no commits)'}")

        if not last_commit:
            # First run — everything is "added"
            log.info("First run detected, indexing all Python files...")
            all_py = self._get_all_python_files()
            log.info(f"Found {len(all_py)} Python files to index")
            return {"added": all_py, "modified": [], "deleted": []}

        if last_commit == current_commit:
            log.info("No new commits; checking working tree changes")
            return self._working_tree_diff()

        log.info(f"Computing diff between {last_commit} and {current_commit}...")
        return self._merge_changes(
            self._diff(last_commit, current_commit),
            self._working_tree_diff(),
        )

    def mark_indexed(self):
        """Call after successful indexing to save current commit."""
        commit = self._get_current_commit()
        self.state_file.write_text(json.dumps({"commit": commit}))

    def _get_current_commit(self) -> str:
        result = subprocess.run(
            ["git", "-c", f"safe.directory={self.repo_path}", "rev-parse", "HEAD"],
            cwd=self.repo_path,
            capture_output=True,
            text=True,
        )
        if result.returncode != 0:
            log.warning(f"Git rev-parse failed (not a git repo?): {result.stderr.strip()}")
            return ""
        return result.stdout.strip()

    def _load_last_commit(self) -> str | None:
        if self.state_file.exists():
            data = json.loads(self.state_file.read_text())
            return data.get("commit")
        return None

    def _diff(self, from_commit: str, to_commit: str) -> dict[str, list[str]]:
        result = subprocess.run(
            [
                "git",
                "-c",
                f"safe.directory={self.repo_path}",
                "diff",
                "--name-status",
                from_commit,
                to_commit,
                "--",
                "*.py",
            ],
            cwd=self.repo_path,
            capture_output=True,
            text=True,
        )

        added, modified, deleted = [], [], []

        for line in result.stdout.strip().splitlines():
            if not line:
                continue
            parts = line.split("\t")
            status = parts[0][0]  # A, M, D, R
            file_path = parts[-1]  # last part handles renames

            if not file_path.endswith(".py"):
                continue
            if status == "A":
                added.append(file_path)
            elif status == "M":
                modified.append(file_path)
            elif status == "D":
                deleted.append(file_path)
            elif status == "R":
                # Rename: old path is parts[1], new path is parts[2]
                if len(parts) >= 3:
                    deleted.append(parts[1])
                    added.append(parts[2])

        return {"added": added, "modified": modified, "deleted": deleted}

    def _working_tree_diff(self) -> dict[str, list[str]]:
        result = subprocess.run(
            [
                "git",
                "-c",
                f"safe.directory={self.repo_path}",
                "status",
                "--porcelain",
                "--untracked-files=all",
                "--",
                "*.py",
            ],
            cwd=self.repo_path,
            capture_output=True,
            text=True,
        )
        added, modified, deleted = [], [], []
        for line in result.stdout.splitlines():
            if len(line) < 4:
                continue
            status = line[:2]
            file_path = line[3:].split(" -> ")[-1]
            if not file_path.endswith(".py"):
                continue
            if "D" in status:
                deleted.append(file_path)
            elif status == "??" or "A" in status:
                added.append(file_path)
            else:
                modified.append(file_path)
        return {"added": added, "modified": modified, "deleted": deleted}

    @staticmethod
    def _merge_changes(*changes: dict[str, list[str]]) -> dict[str, list[str]]:
        final_status: dict[str, str] = {}
        for change in changes:
            for status, paths in change.items():
                for path in paths:
                    final_status[path] = status
        return {
            status: sorted(
                path for path, path_status in final_status.items() if path_status == status
            )
            for status in ("added", "modified", "deleted")
        }

    def _get_all_python_files(self) -> list[str]:
        log.info("Getting all Python files...")
        result = subprocess.run(
            ["git", "-c", f"safe.directory={self.repo_path}", "ls-files", "*.py"],
            cwd=self.repo_path,
            capture_output=True,
            text=True,
        )
        if result.returncode == 0:
            files = [f for f in result.stdout.strip().splitlines() if f.endswith(".py")]
            log.info(f"Found {len(files)} Python files via git ls-files")
            return files
        # fallback: walk filesystem
        log.info("Git ls-files failed, falling back to filesystem walk...")
        files = [
            str(p.relative_to(self.repo_path))
            for p in self.repo_path.rglob("*.py")
            if not any(part.startswith(".") or part in {"__pycache__", "venv", ".venv"} for part in p.parts)
        ]
        log.info(f"Found {len(files)} Python files via filesystem walk")
        return files
