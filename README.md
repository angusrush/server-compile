## server-compile

This is a script which compiles a latex project on a server to avoid frequent local compilations. This is useful, for example, if you are working on an underpowered laptop but have a beefy desktop at home.

### Usage

    server-compile.py path/to/file.tex my-server [--root project-folder]

`my-server` is anything `ssh` accepts. The server needs `rsync` and `latexmk`.

The `.tex` file's folder is copied to `~/.cache/server-compile/<id>/` on the server (one folder
per project, readable only by you), compiled there, and the results are copied back. Use `--root`
when the document reads files from above its own folder; that whole folder is copied instead.

Files you edit during the compile are not overwritten. Hidden files stay local, except
`.latexmkrc`. Results are copied back even when the compile fails, so the `.log` is there to read.
