import os
from pathlib import Path

EXCLUDE_DIRS = {"venv", ".venv", "__pycache__", ".git", "uploads", "data",
                "node_modules", ".idea", ".pytest_cache", ".mypy_cache", "build", "dist"}
EXCLUDE_FILES = {"debug_log.txt", "project_for_ai.txt", "pack.py"}
INCLUDE_EXTS = {".py", ".html", ".css", ".js", ".md", ".txt", ".json", ".yaml", ".yml"}
SPECIAL_FILES = {".gitignore"}

root = Path(".")
files, skipped = [], []

def on_error(err: OSError):
    skipped.append(f"{getattr(err, 'filename', '?')}: {err}")

for dirpath, dirnames, filenames in os.walk(root, onerror=on_error):
    dirnames[:] = sorted(d for d in dirnames if d not in EXCLUDE_DIRS)  # не спускаемся сюда
    for name in filenames:
        if name in EXCLUDE_FILES:
            continue
        p = Path(dirpath) / name
        if p.suffix.lower() in INCLUDE_EXTS or name in SPECIAL_FILES:
            files.append(p)

files.sort(key=lambda p: p.as_posix())

packed = 0
with open("project_for_ai.txt", "w", encoding="utf-8") as out:
    out.write("=== PROJECT STRUCTURE ===\n")
    for p in files:
        out.write(p.as_posix() + "\n")
    out.write("\n=== FILE CONTENTS ===\n\n")
    for p in files:
        try:
            content = p.read_text(encoding="utf-8", errors="replace")
        except OSError as e:
            skipped.append(f"{p.as_posix()}: {e}")
            continue
        out.write(f"--- START FILE: {p.as_posix()} ---\n")
        out.write(content)
        out.write(f"\n--- END FILE: {p.as_posix()} ---\n\n")
        packed += 1

print(f"Готово! Упаковано файлов: {packed} -> project_for_ai.txt")
for s in skipped:
    print("ПРОПУЩЕНО:", s)
