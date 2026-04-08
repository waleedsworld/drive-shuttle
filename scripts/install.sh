#!/usr/bin/env bash
set -euo pipefail

REPO_URL="${DRIVE_SHUTTLE_REPO_URL:-https://github.com/beginnerslvl/drive-shuttle.git}"
INSTALL_ROOT="${DRIVE_SHUTTLE_HOME:-$HOME/.local/share/drive-shuttle}"
BIN_DIR="${DRIVE_SHUTTLE_BIN_DIR:-$HOME/.local/bin}"
SRC_DIR="$INSTALL_ROOT/src"
VENV_DIR="$INSTALL_ROOT/venv"
CONFIG_DIR="$INSTALL_ROOT/state"

log() {
  printf '\n[%s] %s\n' "drive-shuttle" "$1"
}

need_cmd() {
  command -v "$1" >/dev/null 2>&1
}

ensure_macos_deps() {
  if ! need_cmd brew; then
    echo "Homebrew is required for the easiest macOS setup."
    echo "Install it from https://brew.sh and run this script again."
    exit 1
  fi

  local packages=()
  need_cmd git || packages+=("git")
  need_cmd python3 || packages+=("python@3.11")

  if [ "${#packages[@]}" -gt 0 ]; then
    log "Installing macOS dependencies with Homebrew"
    brew install "${packages[@]}"
  fi
}

ensure_linux_deps() {
  if need_cmd git && need_cmd python3 && python3 -m venv --help >/dev/null 2>&1; then
    return
  fi

  if ! need_cmd sudo; then
    echo "Missing system dependencies and sudo is not available."
    echo "Please install git, python3, and python3-venv manually, then rerun this script."
    exit 1
  fi

  if need_cmd apt-get; then
    log "Installing Linux dependencies with apt"
    sudo apt-get update
    sudo apt-get install -y git python3 python3-venv
    return
  fi

  if need_cmd dnf; then
    log "Installing Linux dependencies with dnf"
    sudo dnf install -y git python3
    return
  fi

  if need_cmd pacman; then
    log "Installing Linux dependencies with pacman"
    sudo pacman -Sy --noconfirm git python
    return
  fi

  echo "Unsupported Linux package manager."
  echo "Please install git, python3, and python3-venv manually, then rerun this script."
  exit 1
}

detect_platform() {
  case "$(uname -s)" in
    Darwin) echo "macos" ;;
    Linux) echo "linux" ;;
    *)
      echo "unsupported"
      ;;
  esac
}

prepare_repo() {
  mkdir -p "$INSTALL_ROOT" "$BIN_DIR" "$CONFIG_DIR"

  if [ -d "$SRC_DIR/.git" ]; then
    log "Updating existing Drive Shuttle checkout"
    git -C "$SRC_DIR" fetch origin main --depth=1
    git -C "$SRC_DIR" checkout main
    git -C "$SRC_DIR" reset --hard origin/main
  else
    log "Cloning Drive Shuttle"
    rm -rf "$SRC_DIR"
    git clone --depth=1 "$REPO_URL" "$SRC_DIR"
  fi
}

install_python_env() {
  log "Creating virtual environment"
  python3 -m venv "$VENV_DIR"
  "$VENV_DIR/bin/python" -m pip install --upgrade pip
  "$VENV_DIR/bin/python" -m pip install -r "$SRC_DIR/requirements.txt"
}

install_launcher() {
  log "Installing launcher"
  cat > "$BIN_DIR/drive-shuttle" <<EOF
#!/usr/bin/env bash
export DRIVE_SHUTTLE_CONFIG_DIR="$CONFIG_DIR"
exec "$VENV_DIR/bin/python" "$SRC_DIR/drive_shuttle_cli.py" "\$@"
EOF
  chmod +x "$BIN_DIR/drive-shuttle"
}

print_finish() {
  log "Install complete"
  echo "Launcher: $BIN_DIR/drive-shuttle"
  echo "Config dir: $CONFIG_DIR"
  echo
  echo "Try one of these next:"
  echo "  cp ~/Downloads/client.json $CONFIG_DIR/client.json"
  echo "  drive-shuttle doctor"
  echo "  drive-shuttle upload-web"
  echo "  drive-shuttle backup-web"
  echo
  case ":$PATH:" in
    *":$BIN_DIR:"*) ;;
    *)
      echo "Add this to your shell profile if needed:"
      echo "  export PATH=\"$BIN_DIR:\$PATH\""
      ;;
  esac
}

main() {
  local platform
  platform="$(detect_platform)"

  case "$platform" in
    macos) ensure_macos_deps ;;
    linux) ensure_linux_deps ;;
    *)
      echo "Drive Shuttle install script currently supports macOS and Linux."
      exit 1
      ;;
  esac

  prepare_repo
  install_python_env
  install_launcher
  print_finish
}

main "$@"
