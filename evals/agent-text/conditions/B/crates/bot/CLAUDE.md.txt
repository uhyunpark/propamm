# propamm-bot

- Stop `run`/`record` with `kill -TERM <pid>` (or Ctrl-C): a nohup job started from a non-interactive shell has SIGINT ignored, so SIGTERM is the reliable one.
