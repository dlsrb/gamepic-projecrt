"""
속도 측정 (C19-a): DB마다 임시 사본을 만들어 새 프로세스에서 scale_report.py bench-one으로 잰다 (원본은 읽기만).

  python scripts/perf_check.py data/gamepick.db data/big_base.db 경로/g3000.db [--out data/c19_perf.json]

출력: DB마다 화면 게임 수, 6개 API 중앙값/95%(ms), 요청 안 부분 시간(Catalog 로딩 등)
"""
import argparse
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser()
    parser.add_argument("dbs", nargs="+", type=Path)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args(argv)
    result = {}
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        for i, src in enumerate(args.dbs):
            copy = Path(tmp) / f"{i}.db"
            a = sqlite3.connect(f"{src.resolve().as_uri()}?mode=ro", uri=True)
            b = sqlite3.connect(copy)
            try:
                a.backup(b)
                sys.path.insert(0, str(BASE_DIR))
                from scripts import init_db
                b.executescript(init_db.SCHEMA)   # 서버 시작 때처럼 표 구조를 최신으로 (C19-a 캐시 버전 표 포함)
                b.commit()
            finally:
                a.close()
                b.close()
            env = {k: v for k, v in os.environ.items() if k not in ("DB_PATH", "RATE_LIMITS")}
            env["PYTHONIOENCODING"] = "utf-8"
            done = subprocess.run([sys.executable, str(BASE_DIR / "scripts" / "scale_report.py"), "bench-one", str(copy)],
                                  env=env, capture_output=True, timeout=1800)
            if done.returncode:
                raise SystemExit(done.stderr.decode("utf-8", "replace"))
            data = json.loads(done.stdout.decode("utf-8").strip().splitlines()[-1])
            result[src.name] = data
            speed = " · ".join(f"{k} {v['median_ms']}/{v['p95_ms']}" for k, v in data["speed"].items())
            print(f"{src.name} (게임 {data['counts']['visible_games']}): {speed}")
            print(f"   부분: {data['parts_ms']}")
    if args.out:
        args.out.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
        print("→", args.out)


if __name__ == "__main__":
    main()
