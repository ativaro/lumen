"""Bounded folder listings in a killable worker, shared by Files and Search."""
from collections import deque
import json
import os
from pathlib import Path
import stat
import sys


def scan_source(root, query, hidden, limit, single=False, names=None, classify_links=False):
    """Executed in a killable process: offline FUSE calls cannot block the GUI."""
    terms = query.casefold().split()
    queue, visited, count = deque([root]), 0, 0
    while queue:
        folder = queue.popleft()
        try:
            explicit = single or names is not None
            entries = [Path(folder)] if single else [Path(folder) / name for name in names] if names is not None else os.scandir(folder)
            try:
                for entry in entries:
                    name, path = entry.name, str(entry) if explicit else entry.path
                    if not hidden and name.startswith('.') and not single:
                        continue
                    visited += 1
                    try:
                        folded = name.casefold()
                        matches = all(term in folded for term in terms)
                        if explicit or matches:
                            info = entry.stat(follow_symlinks=False)
                            directory = stat.S_ISDIR(info.st_mode)
                        else:
                            # Most local filesystems supply d_type directly in scandir.
                            directory = entry.is_dir(follow_symlinks=False)
                        if query and directory and not explicit:
                            queue.append(path)
                        if matches:
                            if classify_links and stat.S_ISLNK(info.st_mode):
                                directory = os.path.isdir(path)
                            yield {'path': path, 'name': name, 'directory': directory,
                                   'size': info.st_size, 'modified': info.st_mtime}
                            count += 1
                    except OSError as error:
                        yield {'error': str(error)}
                    if count >= limit or visited >= 100000:
                        yield {'limited': True}
                        return
            finally:
                if not explicit:
                    entries.close()
        except OSError as error:
            yield {'error': str(error)}


def main():
    request = json.loads(sys.stdin.readline())
    for entry in scan_source(**request):
        print(json.dumps(entry), flush=True)


if __name__ == '__main__':
    main()
