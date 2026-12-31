import os
import json
import math
import time
import shutil
import hashlib
from collections import deque
from PIL import Image, ImageChops, ImageDraw, ImageFilter

# 어느 폴더에서 실행해도 이 파일 옆의 assets/ 를 찾도록 처리 (macOS / Windows 공통)
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
ASSETS_DIR = os.path.join(BASE_DIR, "assets")
BACKUP_DIR = os.path.join(BASE_DIR, "raw_assets")
RECORD_PATH = os.path.join(BACKUP_DIR, "normalized.json")  # 이 스크립트가 만든 결과 파일의 지문 기록

BODY_FILES = [
    "idle.png", "blink.png", "happy.png",
    "scratch1.png", "scratch2.png", "scratch3.png", "scratch4.png",
]
TARGET_H = 600
ICON_SIZE = 256
IMAGE_ERRORS = (OSError, ValueError, SyntaxError, Image.DecompressionBombError)  # 그림을 열 수 없을 때


def file_hash(path: str) -> str:
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def load_record() -> dict:
    try:
        with open(RECORD_PATH, encoding="utf-8") as f:
            record = json.load(f)
        return record if isinstance(record, dict) else {}
    except (OSError, ValueError):
        return {}


def load_source(fname: str):
    """
    정리할 그림을 열어 (이미지, 새 그림 여부)를 반환. 파일이 없으면 None.
    - assets의 파일이 지난번 정리 결과 그대로면 raw_assets의 고화질 원본을 다시 사용
    - 조금이라도 다르면 사용자가 새로 넣은 그림으로 처리
    """
    asset_path = os.path.join(ASSETS_DIR, fname)
    backup_path = os.path.join(BACKUP_DIR, fname)
    if not os.path.exists(asset_path):
        return None
    if os.path.exists(backup_path) and file_hash(asset_path) in load_record().get(fname, []):
        try:
            with Image.open(backup_path) as img:
                return img.convert("RGBA"), False
        except IMAGE_ERRORS:
            pass  # 백업이 손상됐으면 assets의 그림을 그대로 사용
    with Image.open(asset_path) as img:
        return img.convert("RGBA"), True


def save_result(img: Image.Image, fname: str, is_new: bool):
    """새 그림이면 원본을 raw_assets에 백업(이전 백업도 보관)한 뒤 정리 결과를 저장"""
    asset_path = os.path.join(ASSETS_DIR, fname)
    backup_path = os.path.join(BACKUP_DIR, fname)
    # 도중에 멈춰도 파일이 깨지지 않도록 임시 파일에 다 쓴 뒤 한 번에 교체
    tmp_paths = [path + ".tmp" for path in (asset_path, backup_path, RECORD_PATH)]
    asset_tmp, backup_tmp, record_tmp = tmp_paths
    os.makedirs(BACKUP_DIR, exist_ok=True)
    try:
        img.save(asset_tmp, format="PNG", optimize=True)
        # 결과를 교체하기 전에 지문부터 기록해, 교체 직후 멈춰도 결과 파일을 새 그림으로 착각하지 않게 함
        record = load_record()
        record[fname] = [file_hash(asset_tmp)] + ([] if is_new else [file_hash(asset_path)])
        with open(record_tmp, "w", encoding="utf-8") as f:
            json.dump(record, f, indent=2)
        if is_new:
            shutil.copy2(asset_path, backup_tmp)
            if os.path.exists(backup_path):
                name, ext = os.path.splitext(fname)
                os.replace(backup_path, os.path.join(BACKUP_DIR, f"{name}.old-{time.time_ns()}{ext}"))
            os.replace(backup_tmp, backup_path)
        os.replace(record_tmp, RECORD_PATH)
        os.replace(asset_tmp, asset_path)
    except OSError as e:
        for path in tmp_paths:
            if os.path.exists(path):
                os.remove(path)
        raise SystemExit(
            f"[오류] {fname}을 저장하지 못했습니다. 그림을 연 프로그램을 닫고, "
            f"디스크 공간을 확인한 뒤 다시 실행해 주세요. ({e})"
        )


def set_aside(fname: str):
    """쓸 수 없는 선택 그림이 화면에 나오지 않도록 raw_assets로 옮겨 보관"""
    name, ext = os.path.splitext(fname)
    new_name = f"{name}.rejected-{time.time_ns()}{ext}"
    os.makedirs(BACKUP_DIR, exist_ok=True)
    os.replace(os.path.join(ASSETS_DIR, fname), os.path.join(BACKUP_DIR, new_name))
    print(f"       이 그림은 빼고 진행합니다. 파일은 raw_assets/{new_name} 에 보관했습니다.")


def remove_outer_bg(img: Image.Image) -> Image.Image:
    """네 모서리가 모두 불투명 흰색 또는 검정색이면 바깥 배경을 투명하게 제거"""
    img = img.convert("RGBA")
    w, h = img.size
    corners = [(0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1)]
    c_vals = [img.getpixel(pt) for pt in corners]

    if not all(a > 240 for _, _, _, a in c_vals):
        return img

    is_white = all(r > 230 and g > 230 and b > 230 for r, g, b, _ in c_vals)
    is_black = all(r < 25 and g < 25 and b < 25 for r, g, b, _ in c_vals)
    if not (is_white or is_black):
        return img

    for pt in corners:
        if img.getpixel(pt)[3] > 0:
            ImageDraw.floodfill(img, pt, (0, 0, 0, 0), thresh=60)
    return img


def keep_main_object_only(img: Image.Image, corner_only: bool = False):
    """
    연결된 픽셀 덩어리를 분석해 메인 캐릭터(또는 꼬리)만 남기고
    떨어져 있는 워터마크·잔여 픽셀을 모두 투명 처리.
    - corner_only=True: 도트 아이콘처럼 수염이 떨어져 있는 경우 우측 하단 구석 조각만 제거
    """
    img = img.convert("RGBA")
    w, h = img.size
    orig_alpha = img.getchannel("A")

    scale = min(1.0, 400.0 / max(w, h))
    sw, sh = max(1, int(round(w * scale))), max(1, int(round(h * scale)))

    # 얇은 수염이 끊기지 않도록 1px 확장 후 덩어리 탐색
    bin_full = orig_alpha.point(lambda a: 255 if a > 12 else 0)
    small = bin_full.resize((sw, sh), Image.Resampling.BILINEAR).point(lambda a: 255 if a > 0 else 0)
    dilated = small.filter(ImageFilter.MaxFilter(3))
    spx = dilated.load()

    visited = [[False] * sw for _ in range(sh)]
    components = []

    for y in range(sh):
        for x in range(sw):
            if spx[x, y] > 0 and not visited[y][x]:
                q = deque([(x, y)])
                visited[y][x] = True
                pts = []
                while q:
                    cx, cy = q.popleft()
                    pts.append((cx, cy))
                    for nx, ny in ((cx + 1, cy), (cx - 1, cy), (cx, cy + 1), (cx, cy - 1)):
                        if 0 <= nx < sw and 0 <= ny < sh and not visited[ny][nx] and spx[nx, ny] > 0:
                            visited[ny][nx] = True
                            q.append((nx, ny))
                components.append(pts)

    if len(components) <= 1:
        return img, 0

    main_comp = max(components, key=len)
    keep_small = Image.new("L", (sw, sh), 0)
    kpx = keep_small.load()
    removed = 0

    for comp in components:
        keep = (comp is main_comp)
        if not keep and corner_only:
            xs = [p[0] for p in comp]
            ys = [p[1] for p in comp]
            # 우측 하단 구석에 있는 조각이 아니면(예: 도트 수염) 유지
            if not (min(xs) > sw * 0.78 and min(ys) > sh * 0.78):
                keep = True

        if keep:
            for x, y in comp:
                kpx[x, y] = 255
        else:
            removed += 1

    if removed == 0:
        return img, 0

    # 원본 안티앨리어싱 외곽선이 잘리지 않게 마스크를 살짝 여유 있게 복원
    keep_small = keep_small.filter(ImageFilter.MaxFilter(5))
    keep_full = keep_small.resize((w, h), Image.Resampling.NEAREST)
    img.putalpha(ImageChops.darker(orig_alpha, keep_full))
    return img, removed


def tight_bbox(img: Image.Image):
    mask = img.getchannel("A").point(lambda a: 255 if a > 15 else 0)
    return mask.getbbox()


def prepare(fname: str, corner_only: bool = False):
    """그림을 열어 배경과 잡티를 지우고 여백을 잘라냄. (이미지, 원본 크기, 제거 개수, 새 그림 여부) 반환"""
    try:
        source = load_source(fname)
    except IMAGE_ERRORS:
        print(f"[경고] {fname}: 그림 파일을 열 수 없습니다. PNG로 다시 저장해서 넣어 주세요.")
        return None
    if source is None:
        return None
    img, is_new = source
    orig_size = img.size
    img, removed = keep_main_object_only(remove_outer_bg(img), corner_only=corner_only)
    bbox = tight_bbox(img)
    if not bbox:
        print(f"[경고] {fname}: 그림이 비어 있거나 배경과 함께 모두 지워졌습니다. 외곽선을 더 진하게 다시 만들어 주세요.")
        return None
    return img.crop(bbox), orig_size, removed, is_new


def has_asset(fname: str) -> bool:
    return os.path.exists(os.path.join(ASSETS_DIR, fname))


def normalize_body_sprites() -> bool:
    ok = True
    processed = {}
    for fname in BODY_FILES:
        if not has_asset(fname):
            continue
        prepared = prepare(fname)
        if not prepared:
            if fname == "idle.png":
                raise SystemExit("필수 그림인 idle.png를 정리하지 못해 멈췄습니다. 다른 파일은 바꾸지 않았습니다.")
            set_aside(fname)
            ok = False
            continue
        cropped, orig_size, removed, is_new = prepared

        cw, ch = cropped.size
        new_w = max(1, int(round(cw * (TARGET_H / ch))))
        scaled = cropped.resize((new_w, TARGET_H), Image.Resampling.LANCZOS)

        mask = scaled.getchannel("A").point(lambda a: 255 if a > 15 else 0)
        lower_bbox = mask.crop((0, int(TARGET_H * 0.65), new_w, TARGET_H)).getbbox()
        anchor_x = ((lower_bbox[0] + lower_bbox[2]) / 2.0) if lower_bbox else (new_w / 2.0)

        processed[fname] = (scaled, anchor_x, orig_size, removed, is_new)

    max_left = max(int(math.ceil(ax)) for _, ax, _, _, _ in processed.values())
    max_right = max(int(math.ceil(im.width - ax)) for im, ax, _, _, _ in processed.values())
    half_w = max(max_left, max_right) + 4
    canvas_w = half_w * 2
    canvas_h = TARGET_H + 4

    for fname, (scaled, anchor_x, orig_size, removed, is_new) in processed.items():
        canvas = Image.new("RGBA", (canvas_w, canvas_h), (0, 0, 0, 0))
        paste_x = half_w - int(round(anchor_x))
        paste_y = canvas_h - scaled.height
        canvas.paste(scaled, (paste_x, paste_y))
        save_result(canvas, fname, is_new)
        print(f"[몸통] {fname:12s}: {orig_size} -> {canvas.size} (잡티/워터마크 {removed}개 제거)")
    return ok


def normalize_tail() -> bool:
    if not has_asset("tail.png"):
        return True
    prepared = prepare("tail.png")
    if not prepared:
        set_aside("tail.png")
        return False
    img, orig_size, removed, is_new = prepared
    img.thumbnail((400, 500), Image.Resampling.LANCZOS)
    save_result(img, "tail.png", is_new)
    print(f"[꼬리] {'tail.png':12s}: {orig_size} -> {img.size} (잡티/워터마크 {removed}개 제거)")
    return True


def normalize_icon() -> bool:
    if not has_asset("icon.png"):
        return True
    prepared = prepare("icon.png", corner_only=True)
    if not prepared:
        set_aside("icon.png")
        return False
    img, orig_size, removed, is_new = prepared
    pad = int(ICON_SIZE * 0.06)
    inner = ICON_SIZE - pad * 2
    img.thumbnail((inner, inner), Image.Resampling.NEAREST)
    canvas = Image.new("RGBA", (ICON_SIZE, ICON_SIZE), (0, 0, 0, 0))
    canvas.paste(img, ((ICON_SIZE - img.width) // 2, (ICON_SIZE - img.height) // 2))
    save_result(canvas, "icon.png", is_new)
    print(f"[아이콘] {'icon.png':10s}: {orig_size} -> {canvas.size} (잡티/워터마크 {removed}개 제거)")
    return True


if __name__ == "__main__":
    if not has_asset("idle.png"):
        raise SystemExit("assets 폴더에 idle.png가 없습니다. 파일 이름과 위치를 확인해 주세요.")
    results = [normalize_body_sprites(), normalize_tail(), normalize_icon()]
    if all(results):
        print("정리 완료!")
    else:
        print("일부 그림을 정리하지 못했습니다. 위의 [경고]를 확인해 주세요.")
