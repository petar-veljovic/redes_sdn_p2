# Funcoes compartilhadas (usado por setup.sh, run_one.sh e run_all.sh)

# Python onde o Mininet (apt) esta instalado
MN_PYTHON=${MN_PYTHON:-/usr/bin/python3}

# Localiza o ryu-manager: variavel RYU_MANAGER > PATH (venv ativo) > busca em $HOME
find_ryu() {
  if [ -n "$RYU_MANAGER" ]; then echo "$RYU_MANAGER"; return; fi
  local r; r=$(command -v ryu-manager)
  if [ -z "$r" ]; then
    r=$(find "$HOME" -maxdepth 8 -type f -path '*/bin/ryu-manager' 2>/dev/null | head -n1)
  fi
  echo "$r"
}

# Python usado pelo ryu-manager (le o shebang)
ryu_python() {
  local py; py=$(head -n1 "$1" | sed 's/^#!//' | awk '{print ($1 ~ /\/env$/) ? $2 : $1}')
  case "$py" in /*) echo "$py" ;; *) command -v "$py" ;; esac
}
