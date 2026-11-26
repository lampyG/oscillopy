#!/usr/bin/env bash
# Removes the oscillo command, its files and the optional shell alias.
# Honors the same OSCILLO_HOME / OSCILLO_BIN overrides as install.sh.

set -euo pipefail

INSTALL_DIR="${OSCILLO_HOME:-$HOME/.local/share/oscillo}"
BIN_DIR="${OSCILLO_BIN:-$HOME/.local/bin}"

say()  { printf '\033[1;36m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m[!]\033[0m %s\n' "$*" >&2; }

if [ -e "$BIN_DIR/oscillo" ]; then
    rm -f "$BIN_DIR/oscillo"
    say "Removed $BIN_DIR/oscillo"
fi

if [ -d "$INSTALL_DIR" ]; then
    rm -rf "$INSTALL_DIR"
    say "Removed $INSTALL_DIR"
fi

# Remove the alias block added by install.sh (marker + following line).
for RC in "$HOME/.bashrc" "$HOME/.zshrc" "$HOME/.config/fish/config.fish"; do
    [ -f "$RC" ] || continue
    if grep -Fq '# added by oscillo installer' "$RC"; then
        sed -i '/# added by oscillo installer/{n;d;}' "$RC"
        sed -i '/# added by oscillo installer/d' "$RC"
        say "Cleaned alias from $RC"
    fi
done

say "Uninstalled. Your source files were not touched."
