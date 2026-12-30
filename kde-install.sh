#!/bin/sh

install -Dm755 pattern.py ~/.local/bin/pattern.py
mkdir -p ~/.local/share/applications ~/.local/share/icons/hicolor/scalable/apps

cat > ~/.local/share/icons/hicolor/scalable/apps/pattern_nonogram.svg <<'EOF'
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">
  <rect x="4" y="4" width="56" height="56" rx="4" fill="#4d4d4d"/>
  <g fill="#fff">
    <rect x="7" y="7" width="16" height="16"/>
    <rect x="41" y="24" width="16" height="16"/>
    <rect x="24" y="41" width="16" height="16"/>
  </g>
  <g fill="#000">
    <rect x="24" y="7" width="16" height="16"/>
    <rect x="41" y="7" width="16" height="16"/>
    <rect x="7" y="24" width="16" height="16"/>
    <rect x="24" y="24" width="16" height="16"/>
    <rect x="41" y="41" width="16" height="16"/>
  </g>
  <rect x="7" y="41" width="16" height="16" fill="#808080"/>
</svg>
EOF

cat > ~/.local/share/applications/pattern-nonogram.desktop <<EOF
[Desktop Entry]
Type=Application
Name=Pattern
GenericName=Nonogram
Comment=Nonograms from the Simon Tatham's games collection
Exec=python3 "$HOME/.local/bin/pattern.py"
Icon=pattern_nonogram
Terminal=false
Categories=Game;LogicGame;
Keywords=nonogram;puzzle;game;
StartupWMClass=Pattern
EOF

kbuildsycoca6
