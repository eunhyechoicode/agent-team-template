#!/usr/bin/env bash
# Mac 호스트에서 깨끗한 macOS VM을 띄우고 지웁니다. Tart가 필요합니다. 사용법: tart_vm.sh prepare "<공개 키>" | up <이름> | down <이름>
# prepare는 lab-mac 이미지를 한 번 만듭니다. up은 그 이미지를 복제해 띄우고 admin@주소를 출력합니다. down은 복제본을 지웁니다.
# 컨트롤러가 다른 컴퓨터면 ssh mac-host bash -s up {name} < scripts/lab/tart_vm.sh 로 부릅니다. 호스트에 이 파일을 두지 않아도 됩니다.
set -eu
export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"  # SSH로 실행하면 PATH에 tart가 없습니다.
image="${LAB_MAC_IMAGE:-lab-mac}"
base="${LAB_MAC_BASE:-ghcr.io/cirruslabs/macos-tahoe-base:latest}"

start() {
  log="${TMPDIR:-/tmp}/$1.log"
  nohup tart run "$1" --no-graphics > "$log" 2>&1 < /dev/null &
  pid=$!
  for _ in $(seq 1 90); do
    kill -0 "$pid" 2> /dev/null || { cat "$log" >&2; exit 1; }  # VM 수 제한에 걸리면 여기서 드러납니다.
    ip="$(tart ip "$1" 2> /dev/null < /dev/null)" && return 0
    sleep 2
  done
  echo "VM이 시작되지 않았습니다: $1" >&2
  exit 1
}

case "$1" in
  prepare)
    building="$image-building"
    tart delete "$building" 2> /dev/null || true
    tart clone "$base" "$building"
    start "$building"
    for _ in $(seq 1 60); do  # 키를 넣기 전이라 SSH 대신 Tart의 게스트 에이전트를 씁니다.
      tart exec "$building" true > /dev/null 2>&1 < /dev/null && break
      sleep 2
    done
    tart exec -i "$building" bash -s "$2" <<'GUEST'
set -eu
mkdir -p ~/.ssh
echo "$1" >> ~/.ssh/authorized_keys
chmod 700 ~/.ssh
chmod 600 ~/.ssh/authorized_keys
# SSH 명령은 ~/.zshenv만 읽습니다.
echo 'export PATH=/usr/local/bin:/opt/homebrew/bin:/opt/homebrew/sbin:$PATH' >> ~/.zshenv
export PATH=/usr/local/bin:/opt/homebrew/bin:/opt/homebrew/sbin:$PATH
command -v node > /dev/null || curl -fsSL "https://nodejs.org/dist/v22.22.1/node-v22.22.1-darwin-arm64.tar.gz" | sudo tar -xz -C /usr/local --strip-components=1
python3 --version
git --version
node --version
GUEST
    tart stop "$building"
    tart delete "$image" 2> /dev/null || true
    tart rename "$building" "$image"
    ;;
  up)
    tart clone "$image" "$2"
    start "$2"
    echo "admin@$ip"
    ;;
  down)
    tart stop "$2" --timeout 5 2> /dev/null || true
    tart delete "$2"
    rm -f "${TMPDIR:-/tmp}/$2.log"
    ;;
esac
