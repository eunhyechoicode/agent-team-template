#!/usr/bin/env bash
# QEMU로 깨끗한 Linux VM을 띄우고 지웁니다. 사용법: qemu_vm.sh up|down <이름>. up은 user@127.0.0.1:포트를 출력합니다.
# 기본 이미지 위에 오버레이 디스크(변경분만 담는 파일)만 만들어, VM을 지우면 아무것도 남지 않습니다. KVM이 필요합니다.
set -eu
action="$1"
name="$2"
home="${LAB_VM_DIR:-$HOME/.cache/lab-vm}"
key="${LAB_VM_KEY:-$HOME/.ssh/lab_vm}"
base="$home/base.img"
url="${LAB_VM_IMAGE:-https://cloud-images.ubuntu.com/noble/current/noble-server-cloudimg-amd64.img}"
dir="$home/$name"
here="$(cd "$(dirname "$0")" && pwd)"
ssh_options=(-i "$key" -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR -o ConnectTimeout=5)
case "$action" in
  up)
    mkdir -p "$dir" "$(dirname "$key")"
    command -v qemu-system-x86_64 >/dev/null || { sudo -n apt-get update -qq >&2; sudo -n apt-get install -y -qq qemu-system-x86 qemu-utils cloud-image-utils >&2; }
    [ -w /dev/kvm ] || sudo -n chmod 666 /dev/kvm
    [ -f "$base" ] || { curl -fsSL -o "$base.part" "$url"; mv "$base.part" "$base"; }
    [ -f "$key" ] || ssh-keygen -q -t ed25519 -N '' -f "$key"
    port="$(python3 -c 'import socket; s = socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1])')"
    qemu-img create -q -f qcow2 -F qcow2 -b "$base" "$dir/disk.qcow2" "${LAB_VM_DISK:-30G}"
    printf 'instance-id: %s\nlocal-hostname: lab\n' "$name" > "$dir/meta-data"
    printf '#cloud-config\nusers:\n  - name: lab\n    sudo: ALL=(ALL) NOPASSWD:ALL\n    shell: /bin/bash\n    ssh_authorized_keys:\n      - %s\n' "$(cat "$key.pub")" > "$dir/user-data"
    cloud-localds "$dir/seed.iso" "$dir/user-data" "$dir/meta-data"
    qemu-system-x86_64 -enable-kvm -cpu host -m "${LAB_VM_MEMORY:-4096}" -smp "${LAB_VM_CPUS:-2}" -display none -daemonize -pidfile "$dir/pid" \
      -drive "file=$dir/disk.qcow2,if=virtio" -drive "file=$dir/seed.iso,if=virtio,format=raw" \
      -nic "user,model=virtio-net-pci,hostfwd=tcp:127.0.0.1:$port-:22" >&2
    for _ in $(seq 1 90); do
      ssh "${ssh_options[@]}" -p "$port" lab@127.0.0.1 true 2>/dev/null && break
      sleep 2
    done
    ssh "${ssh_options[@]}" -p "$port" lab@127.0.0.1 'sudo bash -s' < "$here/prepare_vm.sh" >&2
    echo "lab@127.0.0.1:$port"
    ;;
  down)
    [ -f "$dir/pid" ] && sudo -n kill "$(cat "$dir/pid")" 2>/dev/null || { [ -f "$dir/pid" ] && kill "$(cat "$dir/pid")" 2>/dev/null; } || true
    rm -rf "$dir"
    ;;
esac
