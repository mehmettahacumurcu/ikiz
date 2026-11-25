"""Starts a stdio MCP server with environment variables given as arguments:

    python mcp_env.py --env KEY=VALUE [--env KEY=VALUE ...] -- <command> [args...]

Goose Desktop drops an extension's `envs` when it opens a session (the CLI keeps them), so ikiz passes the
settings its extensions need (none of them secret) on the command line. The child inherits stdin/stdout.
"""
import os
import subprocess
import sys


def split(argv):
    env, rest = {}, list(argv)
    while rest and rest[0] != "--":
        flag = rest.pop(0)
        if flag == "--env" and rest:
            k, _, v = rest.pop(0).partition("=")
            env[k] = v
        elif flag.startswith("--env="):
            k, _, v = flag[6:].partition("=")
            env[k] = v
    return env, rest[1:] if rest and rest[0] == "--" else rest


if __name__ == "__main__":
    extra, cmd = split(sys.argv[1:])
    if not cmd:
        sys.exit("mcp_env.py: komut yok")
    sys.exit(subprocess.call(cmd, env={**os.environ, **extra}))
