#!/usr/bin/env python3
#
# server-compile compiles a latex document on a remote server to avoid frequent
# compilation on a laptop.
#
# Copyright (C) 2018 Angus Rush
#
# This program is free software: you can redistribute it and/or modify it under
# the terms of the GNU General Public License as published by the Free Software
# Foundation, either version 3 of the License, or (at your option) any later
# version.
#
# This program is distributed in the hope that it will be useful, but WITHOUT
# ANY WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS
# FOR A PARTICULAR PURPOSE.  See the GNU General Public License for more
# details.
#
# You should have received a copy of the GNU General Public License along with
# this program.  If not, see <https://www.gnu.org/licenses/>.

import argparse
import gzip
import hashlib
import os
import shlex
import subprocess
import sys

LATEXMK_COMMAND = ["latexmk", "-pdf", "-interaction=nonstopmode", "-synctex=1", "-verbose", "-f"]

# Relative to the home folder on the server. Each project gets its own folder.
SERVER_CACHE_DIR = ".cache/server-compile"

# Hidden files and folders (.git, editor swap files) stay local, except the
# project's latexmk settings.
SYNC_FILTERS = ["--include=.latexmkrc", "--exclude=.*"]

# Never copy sources back: they may have been edited during the compile.
SOURCE_PATTERNS = ["*.tex", "*.bib", "*.sty", "*.cls"]


def ssh_command():
    """ssh with one shared connection for every step of a compile (and for
    compiles in the next few minutes), so there is only one login."""
    base = os.environ.get("XDG_RUNTIME_DIR") or os.path.expanduser("~/.ssh")
    sockets = os.path.join(base, "server-compile")
    os.makedirs(sockets, mode=0o700, exist_ok=True)
    return ["ssh", "-o", "ControlMaster=auto", "-o", f"ControlPath={sockets}/%C",
            "-o", "ControlPersist=10m"]


def run(cmd, what):
    """Run cmd; on failure, report what failed and exit with its exit code."""
    try:
        return subprocess.run(cmd, check=True)
    except subprocess.CalledProcessError as err:
        sys.exit(f"{what} failed with exit code {err.returncode}.")


def remote_project_dir(ssh, server, local_folder):
    """Create this project's folder on the server; return its absolute path."""
    key = hashlib.sha256(local_folder.encode()).hexdigest()[:16]
    rel = f"{SERVER_CACHE_DIR}/{key}"
    script = f"umask 077 && mkdir -p {shlex.quote(rel)} && cd {shlex.quote(rel)} && pwd -P"
    try:
        out = subprocess.run([*ssh, server, script], check=True,
                             stdout=subprocess.PIPE, text=True).stdout
    except subprocess.CalledProcessError as err:
        sys.exit(f"Setting up the folder on {server} failed with exit code {err.returncode}.")
    return rel, out.strip()


def sync_forward(ssh, local_folder, server, remote_rel):
    # --delete so files removed locally don't linger on the server.
    run(["rsync", "-e", shlex.join(ssh), "-a", "-h", "--delete", *SYNC_FILTERS, "--info=progress2",
         local_folder + "/", f"{server}:{remote_rel}/"],
        "Syncing to the server")


def sync_back(ssh, server, remote_rel, local_folder):
    # --update skips anything that is newer locally, i.e. edited during the compile.
    excludes = [f"--exclude={p}" for p in SOURCE_PATTERNS]
    run(["rsync", "-e", shlex.join(ssh), "-a", "-h", "--update", *SYNC_FILTERS, *excludes, "--info=progress2",
         f"{server}:{remote_rel}/", local_folder + "/"],
        "Syncing back from the server")


def fix_synctex(gzfile, remote_dir, local_folder):
    """Point the synctex file's source paths at the local copies instead of the server's."""
    if not os.path.exists(gzfile):
        print(f"No {gzfile} found; skipping the synctex fix.")
        return

    prefix = remote_dir + "/"
    stat = os.stat(gzfile)
    with gzip.open(gzfile, "rt") as fin:
        lines = fin.readlines()

    fixed = []
    for line in lines:
        if line.startswith("Input:"):
            _, tag, path = line.rstrip("\n").split(":", 2)
            if path.startswith(prefix):
                path = os.path.normpath(os.path.join(local_folder, path[len(prefix):]))
                line = f"Input:{tag}:{path}\n"
        fixed.append(line)

    tmp = gzfile + ".tmp"
    with gzip.open(tmp, "wt") as fout:
        fout.writelines(fixed)
    # Keep the server's timestamp, so the next sync back (--update) still
    # sees a fresh compile as newer, whatever the two clocks say.
    os.utime(tmp, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    os.replace(tmp, gzfile)


def main():
    parser = argparse.ArgumentParser(description="Compile file.tex on a remote server")
    parser.add_argument("filepath", metavar="file.tex", help=".tex file to be compiled")
    parser.add_argument("server", help="ssh name of the server, e.g. angus-server.duckdns.org")
    parser.add_argument("--root", metavar="FOLDER",
                        help="project folder to copy to the server (default: the folder "
                             "holding file.tex); use when file.tex reads files from above its own folder")
    args = parser.parse_args()

    if not os.path.isfile(args.filepath):
        sys.exit(f"{args.filepath} is not a file.")

    path = os.path.abspath(args.filepath)
    folder, filename = os.path.split(path)
    stem = os.path.splitext(filename)[0]
    server = args.server

    root = os.path.abspath(args.root) if args.root else folder
    if not os.path.isdir(root):
        sys.exit(f"--root {args.root} is not a folder.")
    if os.path.commonpath([root, path]) != root:
        sys.exit(f"{args.filepath} is not inside --root {args.root}.")
    subfolder = os.path.relpath(folder, root)

    ssh = ssh_command()
    remote_rel, remote_dir = remote_project_dir(ssh, server, root)

    print(f"Syncing {root} to {server}:{remote_dir} ...")
    sync_forward(ssh, root, server, remote_rel)

    remote_cwd = remote_rel if subfolder == "." else f"{remote_rel}/{subfolder}"
    remote_cmd = (f"cd {shlex.quote(remote_cwd)} && "
                  + shlex.join([*LATEXMK_COMMAND, filename]))

    print("\n----- latexmk output begins here -----\n")
    latexmk = subprocess.run([*ssh, server, remote_cmd])
    print("\n------ latexmk output ends here ------\n")

    # Sync back even after a failed compile, so the log is here to read.
    print("Syncing back...")
    sync_back(ssh, server, remote_rel, root)

    synctex = os.path.join(folder, stem + ".synctex.gz")
    print(f"Fixing paths in {synctex} ...")
    fix_synctex(synctex, remote_dir, root)

    if latexmk.returncode != 0:
        log = os.path.join(folder, stem + ".log")
        sys.exit(f"latexmk on the server failed with exit code {latexmk.returncode}. See {log}.")
    print("Done!")


if __name__ == "__main__":
    main()
