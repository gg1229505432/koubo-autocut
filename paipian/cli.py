"""一键出片用的命令行：按现成的时间表直接生成剪映草稿，不打开网页、不再让 AI 猜时间。

    python3 -m paipian.cli 时间表.json            写进剪映草稿库（剪映要先退出）
    python3 -m paipian.cli 时间表.json --to 文件夹  只放到这个文件夹，不碰剪映
    python3 -m paipian.cli 时间表.json --check     只看能排成几条轨道，不生成

时间表（路径都写绝对路径，时间是秒）：
    {"name": "草稿名", "main": "口播.mov", "srt": "口播.srt", "fps": 30,
     "clips": [{"path": "01_确认单.mov", "start": 0, "layer": "board"}, {"path": "02_xx.mov", "start": 3.2}]}

layer 是 board 的固定放在第二条轨道，其余特效从第三条开始排，所以特效永远盖在榜单上面；
layer 是 sub 的是字幕，单独放在最上面一条。
最后一行打印 JSON 结果，给 remotion 项目的一键出片读。
"""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import jianying_draft as draft  # noqa: E402
from paipian.api import CANVAS, FRAMES, probe  # noqa: E402
from jianying_draft import DEFAULT_ROOT, US, file_signature, norm, safe_name  # noqa: E402


def local(value):
    path = Path(str(value)).expanduser()
    if not path.is_absolute():
        raise ValueError(f"请写绝对路径「{value}」")
    if not path.is_file():
        raise ValueError(f"找不到素材「{path}」")
    return path.resolve()


def plan(spec):
    """和排片页的 api.plan 排出同样结构的数据，只是素材可以来自不同文件夹。"""
    name = safe_name(str(spec.get("name", "")).strip())
    fps = spec.get("fps", 30)
    ratio = spec.get("canvas", "9:16")
    if fps not in FRAMES or ratio not in CANVAS:
        raise ValueError("不支持的画幅或帧率")
    main = local(spec["main"])
    media, files, names = {}, {}, {}

    def add(path):
        safe_name(path.name, True)
        if names.setdefault(norm(path.name), path) != path:
            raise ValueError(f"两个素材同名「{path.name}」，请先改名")
        if path not in media:
            signature = file_signature(path)
            media[path] = probe(path)
            files[path] = (path, signature)
        return media[path]["duration"]

    length = add(main)
    clips = [dict(path=main, source=0, start=0, duration=length, lane=0, volume=1.0)]
    ends = [length]
    rows = spec.get("clips", [])
    board = [r for r in rows if r.get("layer") == "board"]
    subs = [r for r in rows if r.get("layer") == "sub"]
    effects = [r for r in rows if r.get("layer") not in ("board", "sub")]
    for row in [r for part in (board, effects, subs) for r in sorted(part, key=lambda r: r["start"])]:
        layer = row.get("layer")
        first = len(ends) if layer == "sub" else 1 if layer == "board" or not board else 2
        path = local(row["path"])
        start = round(float(row["start"]) * US)
        if start < 0:
            raise ValueError(f"「{path.name}」的时间不能小于 0")
        duration = add(path)
        if layer in ("board", "sub"):
            duration = min(duration, max(US, length - start))  # 榜单、字幕不比口播长，免得片尾多出一截黑屏
        while len(ends) <= first:
            ends.append(0)
        lane = next((i for i in range(first, len(ends)) if ends[i] <= start), len(ends))
        if lane == len(ends):
            ends.append(0)
        ends[lane] = start + duration
        clips.append(dict(path=path, source=0, start=start, duration=duration, lane=lane,
                          volume=0.0 if spec.get("mute") else 1.0))
    srt = ""
    if spec.get("srt"):
        raw = local(spec["srt"]).read_bytes()
        try:
            srt = raw.decode("utf-8-sig")
        except UnicodeError:
            srt = raw.decode("gb18030")
    return dict(name=name, canvas=CANVAS[ratio], fps=fps, clips=clips, media=media, local_files=files,
                tracks=len(ends), duration=max(c["start"] + c["duration"] for c in clips),
                size=sum(m["size"] for m in media.values()), upload_size=0,
                maintrack_adsorb=False, free_layers=True, notes=[], srt=srt)


def main():
    parser = argparse.ArgumentParser(description="按时间表生成剪映草稿")
    parser.add_argument("spec", help="时间表 JSON")
    parser.add_argument("--to", help="放到这个文件夹，不写进剪映草稿库")
    parser.add_argument("--check", action="store_true", help="只检查，不生成")
    args = parser.parse_args()
    try:
        data = plan(json.loads(Path(args.spec).read_text(encoding="utf-8")))
        if args.check:
            result = dict(tracks=data["tracks"], count=len(data["clips"]), duration=data["duration"], size=data["size"])
        else:
            root = Path(args.to).expanduser() if args.to else DEFAULT_ROOT
            if args.to:
                root.mkdir(parents=True, exist_ok=True)
            result = draft.export_timeline(data, root.resolve(), not args.to)
    except (ValueError, KeyError, TypeError, OSError) as exc:
        message = f"时间表缺少 {exc}" if isinstance(exc, KeyError) else str(exc)
        print("::error " + json.dumps({"error": message}, ensure_ascii=False))
        return 1
    print("::result " + json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
