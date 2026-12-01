#!/bin/bash
# Double-click this once to install (or update) Claude Dictate on this Mac.
# It opens a Terminal window while it works -- it's installing a Python
# runtime and packages, not just copying a file -- and closes the gap once
# it's done. The app it builds, ~/Applications/Claude Dictate, never does.
cd "$(dirname "$0")"
exec ./install_mac.sh
