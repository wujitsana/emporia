"""The host-neutral guard: the Hermes plugin's key guard as a command any host with a pre-tool hook can call.

`emporia guard check` reads one tool call as JSON on stdin and prints one verdict (`check`); `core` loads the plugin's rule
files (one copy in git) as a private package and gives them the two seams they expose; `hosts` is data only (a host's tool
names, its own config files, its output format); `wiring` prints the hook entry a host's config takes.
"""
