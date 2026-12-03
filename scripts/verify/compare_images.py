#!/usr/bin/env python3
"""렌더링 결과를 기준 이미지와 비교합니다. 표준 라이브러리만 쓰고 8, 16비트 PNG(팔레트, 인터레이스 제외)를 읽습니다.
사용법: compare_images.py <기준 폴더> <결과 폴더> --device mac [--pixel 0.1] [--max-diff 0.1] [--diff-dir 폴더] [--findings 파일] [--update]
실패가 있으면 종료 코드 1입니다. 기본값은 화소 오차 0.1, 다른 화소 0.1%로 three.js의 e2e 테스트와 같은 크기입니다.
장비마다 기준 폴더를 따로 둡니다. --update는 결과를 기준으로 복사하며, 비교 이미지를 사람이 본 뒤 별도 PR로 올립니다."""
import argparse
import json
import shutil
import struct
import sys
import zlib
from pathlib import Path

SIGNATURE = b"\x89PNG\r\n\x1a\n"
CHANNELS = {0: 1, 2: 3, 4: 2, 6: 4}


def unfilter(kind, row, prev, step):
    for i in range(len(row)):
        left = row[i - step] if i >= step else 0
        up = prev[i]
        if kind == 1:
            row[i] = (row[i] + left) & 255
        elif kind == 2:
            row[i] = (row[i] + up) & 255
        elif kind == 3:
            row[i] = (row[i] + (left + up) // 2) & 255
        elif kind == 4:
            corner = prev[i - step] if i >= step else 0
            total = left + up - corner
            near = min((abs(total - left), 0, left), (abs(total - up), 1, up), (abs(total - corner), 2, corner))[2]
            row[i] = (row[i] + near) & 255


def read_png(path):
    """(너비, 높이, 8비트 RGBA 바이트)를 돌려줍니다."""
    raw = Path(path).read_bytes()
    if raw[:8] != SIGNATURE:
        raise ValueError("PNG가 아닙니다")
    pos, head, chunks = 8, None, []
    while pos < len(raw):
        size, kind = struct.unpack(">I4s", raw[pos:pos + 8])
        if kind == b"IHDR":
            head = struct.unpack(">IIBBBBB", raw[pos + 8:pos + 21])
        elif kind == b"IDAT":
            chunks.append(raw[pos + 8:pos + 8 + size])
        elif kind == b"IEND":
            break
        pos += 12 + size
    if head is None:
        raise ValueError("IHDR가 없습니다")
    width, height, depth, color, _, _, interlace = head
    if color not in CHANNELS or depth not in (8, 16) or interlace:
        raise ValueError(f"지원하지 않는 PNG 형식입니다: 색 {color}, 깊이 {depth}, 인터레이스 {interlace}")
    channels, size = CHANNELS[color], depth // 8
    step, stride = channels * size, width * channels * size
    data = zlib.decompress(b"".join(chunks))
    out, prev, pos = bytearray(width * height * 4), bytearray(stride), 0
    for y in range(height):
        row = bytearray(data[pos + 1:pos + 1 + stride])
        unfilter(data[pos], row, prev, step)
        pos += stride + 1
        prev = row
        for x in range(width):
            p = [row[x * step + c * size] for c in range(channels)]  # 16비트는 위쪽 바이트만 봅니다.
            r, g, b = (p[0], p[0], p[0]) if channels <= 2 else p[:3]
            alpha = p[1] if channels == 2 else (p[3] if channels == 4 else 255)
            out[(y * width + x) * 4:(y * width + x + 1) * 4] = bytes((r, g, b, alpha))
    return width, height, bytes(out)


def write_png(path, width, height, rgba):
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    rows = b"".join(b"\x00" + rgba[y * width * 4:(y + 1) * width * 4] for y in range(height))
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_bytes(SIGNATURE + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


def compare(expected, actual, pixel):
    """다른 화소 수와 비교 이미지를 돌려줍니다. 비교 이미지는 다른 화소가 빨강, 나머지는 흐린 기준 이미지입니다."""
    limit = pixel * 255
    diff, count = bytearray(len(expected)), 0
    for i in range(0, len(expected), 4):
        if max(abs(expected[i + c] - actual[i + c]) for c in range(4)) > limit:
            diff[i:i + 4] = b"\xff\x00\x00\xff"
            count += 1
        else:
            shade = 192 + expected[i + 1] // 4
            diff[i:i + 4] = bytes((shade, shade, shade, 255))
    return count, bytes(diff)


def main():
    # Windows 러너의 기본 인코딩은 한글을 쓰지 못해 출력하다 죽었습니다.
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
    parser = argparse.ArgumentParser()
    parser.add_argument("baseline")
    parser.add_argument("results")
    parser.add_argument("--device", default="장비")
    parser.add_argument("--pixel", type=float, default=0.1)
    parser.add_argument("--max-diff", type=float, default=0.1, help="허용하는 다른 화소 비율(%%)")
    parser.add_argument("--diff-dir")
    parser.add_argument("--findings")
    parser.add_argument("--update", action="store_true")
    args = parser.parse_args()
    base, results = Path(args.baseline), Path(args.results)
    names = sorted({p.relative_to(base) for p in base.rglob("*.png")} | {p.relative_to(results) for p in results.rglob("*.png")})
    if args.update:
        for name in names:
            if (results / name).exists():
                (base / name).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(results / name, base / name)
        print(f"기준 이미지 갱신 {len(names)}개: {base}")
        return 0
    findings = []

    def fail(name, what, evidence=""):
        print(f"실패 {name}: {what}")
        findings.append({"title": f"렌더링 기준과 다름: {name} ({args.device})", "detail": what, "evidence": evidence})

    for name in names:
        if not (base / name).exists():
            fail(name, "기준 이미지가 없습니다. 결과를 사람이 확인한 뒤 기준으로 올립니다.")
        elif not (results / name).exists():
            fail(name, "렌더링 결과가 없습니다. 렌더링 명령의 로그를 확인합니다.")
        else:
            try:
                w1, h1, expected = read_png(base / name)
                w2, h2, actual = read_png(results / name)
            except (ValueError, zlib.error, struct.error) as exc:
                fail(name, f"이미지를 읽지 못했습니다: {exc}")
                continue
            if (w1, h1) != (w2, h2):
                fail(name, f"크기가 다릅니다: 기준 {w1}x{h1}, 결과 {w2}x{h2}")
                continue
            if expected == actual:
                print(f"같음 {name}")
                continue
            count, diff = compare(expected, actual, args.pixel)
            percent = count * 100 / (w1 * h1)
            if percent <= args.max_diff:
                print(f"허용 범위 {name}: 다른 화소 {percent:.3f}%")
                continue
            evidence = ""
            if args.diff_dir:
                write_png(Path(args.diff_dir) / name, w1, h1, diff)
                evidence = (Path(args.diff_dir) / name).as_posix()
            fail(name, f"다른 화소 {percent:.3f}%, 허용 {args.max_diff}%", evidence)
    if args.findings:
        Path(args.findings).parent.mkdir(parents=True, exist_ok=True)
        Path(args.findings).write_text(json.dumps(findings, ensure_ascii=False, indent=1), encoding="utf-8")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
