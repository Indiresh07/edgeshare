#!/bin/bash
# Installs edgeshare as the `share` command in ~/.local/bin
set -e
mkdir -p ~/.local/bin ~/.local/opt/edgeshare
cp "$(dirname "$0")/edgeshare.py" ~/.local/opt/edgeshare/edgeshare.py
cat > ~/.local/bin/share <<'EOS'
#!/bin/bash
exec python3 ~/.local/opt/edgeshare/edgeshare.py "$@"
EOS
chmod +x ~/.local/bin/share
command -v adb >/dev/null || echo "Note: adb not found. Install it: sudo apt install adb (or use the one bundled with scrcpy)."
[ "$XDG_SESSION_TYPE" = x11 ] || echo "Note: you are not on Xorg. Log in with 'Ubuntu on Xorg' before running share."
echo "Installed. Run: share"
