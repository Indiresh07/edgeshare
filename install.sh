#!/bin/bash
# Installs edgeshare as the `share` command in ~/.local/bin
set -e
mkdir -p ~/.local/bin ~/.local/opt/edgeshare
src=$(dirname "$0")
cp "$src/edgeshare.py" "$src/drop_target.py" "$src/transfer.py" "$src/receive.py" "$src/receive.html" ~/.local/opt/edgeshare/
cat > ~/.local/bin/share <<'EOS'
#!/bin/bash
export PATH="$HOME/.local/bin:$PATH"
exec python3 ~/.local/opt/edgeshare/edgeshare.py "$@"
EOS
chmod +x ~/.local/bin/share
command -v adb >/dev/null || echo "Note: adb not found. Install it: sudo apt install adb (or use the one bundled with scrcpy)."
[ "$XDG_SESSION_TYPE" = x11 ] || echo "Note: you are not on Xorg. Log in with 'Ubuntu on Xorg' before running share."
echo "Installed. Run: share"
