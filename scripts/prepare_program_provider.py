"""Install the approved private PAIR export into the local V3 server dependencies."""
import argparse
import hashlib
import io
import tarfile
import tempfile
from pathlib import Path

PACKAGE = "0.3.0-rc.6"
SHA256 = "6ce9f8f035fc87d901cbcdb87c7a7cb190fea8b53600323f3841cb4786b60dcb"
RUNTIME = Path(__file__).resolve().parents[1] / "apps/server/pair-provider"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    data = parser.parse_args().archive.read_bytes()
    if hashlib.sha256(data).hexdigest() != SHA256:
        parser.error(f"Expected the verified @pair/llm-provider {PACKAGE} archive")
    modules = RUNTIME / "node_modules"
    if not (modules / "@earendil-works/pi-ai/package.json").is_file():
        parser.error("Run npm ci --prefix apps/server/pair-provider first")
    target = modules / "@pair/llm-provider"
    target.parent.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
            archive.extractall(tmp, filter="data")
        if target.is_symlink():
            parser.error("Unexpected link at PAIR destination")
        if target.exists():
            target.rename(Path(tmp) / "previous")
        (Path(tmp) / "package").rename(target)
    print(f"Installed @pair/llm-provider {PACKAGE} in the local V3 runtime.")


if __name__ == "__main__":
    main()
