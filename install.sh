#!/usr/bin/env bash
# Install the remarkable skills into Claude Code by symlinking, and create the rmk command.
# Usage: ./install.sh          (safe to re-run)
set -euo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SKILLS="${CLAUDE_SKILLS_DIR:-$HOME/.claude/skills}"
CONF="${RMK_CONFIG:-$HOME/.config/rmk}"
mkdir -p "$SKILLS" "$HOME/.local/bin" "$CONF"
chmod 700 "$CONF"

for s in remarkable remarkable-watch remarkable-check rmsesh; do
  target="$SKILLS/$s"
  if [ -e "$target" ] && [ ! -L "$target" ]; then
    # park outside the skills dir, or Claude Code would load the old copy as a second skill
    bak="$(dirname "$SKILLS")/skills_backup/$s.$(date +%Y%m%d%H%M%S)"
    mkdir -p "$(dirname "$bak")"; mv "$target" "$bak"; echo "moved existing $target to $bak"
  fi
  ln -sfn "$REPO/skills/$s" "$target"
  echo "linked $target -> $REPO/skills/$s"
done

for f in config.json policy.json policy.md project_setup.md; do
  [ -e "$CONF/$f" ] || { cp "$REPO/config.example/$f" "$CONF/$f"; echo "created $CONF/$f (edit it)"; }
done
[ -e "$CONF/reviewer_habits.md" ] || cp "$REPO/skills/remarkable/templates/reviewer_habits.md" "$CONF/reviewer_habits.md"

PY=$(python3 -c "import json,os;print(os.path.expanduser(json.load(open('$CONF/config.json')).get('python','python3')))")
cat > "$HOME/.local/bin/rmk" <<WRAP
#!/usr/bin/env bash
exec "$PY" "$REPO/skills/remarkable/scripts/rmk.py" "\$@"
WRAP
chmod +x "$HOME/.local/bin/rmk"
echo "created ~/.local/bin/rmk (python: $PY)"
"$PY" -c "import numpy, PIL, scipy" 2>/dev/null || echo "WARNING: $PY lacks numpy / Pillow / scipy (pip install numpy pillow scipy)"
PDFPY=$(python3 -c "import json,os;c=json.load(open('$CONF/config.json'));print(os.path.expanduser(c.get('pdf_python',os.path.join(c.get('rmk_home','~/.local/share/rmk'),'rmc_venv/bin/python'))))")
"$PDFPY" -c "import pypdf" 2>/dev/null || echo "NOTE: no pypdf in $PDFPY; rmk pad needs it (see README, Setup)"
for t in pdftoppm pdftotext pdfinfo pdfimages pdfdetach; do command -v $t >/dev/null || echo "WARNING: $t not found (install poppler-utils)"; done
