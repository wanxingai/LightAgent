"""Check one installed LightAgent wheel profile in a disposable venv."""

import argparse
import hashlib
import importlib
import importlib.metadata as metadata
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from zipfile import ZipFile


EXTRAS = {
    "mcp": ("mcp", "mcp", "ClientSession"),
    "mem0": ("mem0ai", "mem0", "Memory"),
    "langfuse": ("langfuse", "langfuse.openai", "openai"),
    "litellm": ("litellm", "litellm", "completion"),
    "oss": ("boto3", "boto3", "client"),
    "nos": ("boto3", "boto3", "client"),
    "signing": ("cryptography", "cryptography.hazmat.primitives.asymmetric.ed25519", "Ed25519PrivateKey"),
}


def verify(wheel: Path, profile: str):
    config = Path(sys.prefix) / "pyvenv.cfg"
    if not config.exists() or "include-system-site-packages = false" not in config.read_text().lower():
        raise RuntimeError("use a clean venv without inherited site packages")
    subprocess.run([sys.executable, "-I", "-m", "pip", "check"], check=True, stdout=sys.stderr)
    os.environ.update(LANGFUSE_TRACING_ENABLED="false", LITELLM_LOCAL_MODEL_COST_MAP="True",
                      MEM0_TELEMETRY="false", AWS_EC2_METADATA_DISABLED="true")
    import LightAgent

    dist = metadata.distribution("lightagent")
    origin = Path(LightAgent.__file__).resolve()
    expected = dist.locate_file("LightAgent/__init__.py").resolve()
    if not origin.is_relative_to(Path(sys.prefix).resolve()) or origin != expected:
        raise RuntimeError("LightAgent must be imported from the venv, not the checkout")
    with ZipFile(wheel) as archive:
        sources = [p for p in archive.namelist() if p.startswith("LightAgent/") and p.endswith(".py")]
        if not sources or any(dist.locate_file(p).read_bytes() != archive.read(p) for p in sources):
            raise RuntimeError("installed sources do not match the candidate wheel")
    if LightAgent.__version__ != dist.version:
        raise RuntimeError("package and distribution versions disagree")
    if set(dist.metadata.get_all("Provides-Extra") or []) != set(EXTRAS) | {"all"}:
        raise RuntimeError("unexpected extras in wheel metadata")

    installed = {d.name.lower(): d.version for d in metadata.distributions() if d.name}
    optional = {package for package, _, _ in EXTRAS.values()} & installed.keys()
    if profile == "base" and optional:
        raise RuntimeError(f"optional packages in base environment: {sorted(optional)}")
    selected = [] if profile == "base" else profile.split(",")
    if profile == "all":
        selected = list(EXTRAS)
    for extra in selected:
        package, module, symbol = EXTRAS[extra]
        if package not in optional or not hasattr(importlib.import_module(module), symbol):
            raise RuntimeError(f"missing integration: {extra}")

    # Skills and the Codex tool bridge must remain importable without the MCP SDK.
    from LightAgent import MCPToolBridge, SkillManager
    if not callable(MCPToolBridge) or not callable(SkillManager):
        raise RuntimeError("missing base API")
    agent = LightAgent.LightAgent(model="offline", api_key="test", auto_discover_skills=False)
    message = SimpleNamespace(content="hello", tool_calls=[])
    reply = SimpleNamespace(choices=[SimpleNamespace(message=message)])
    agent.client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=lambda **kw: reply)))
    if agent.run("hello") != "hello":
        raise RuntimeError("offline agent call failed")
    return {"profile": profile, "version": dist.version, "python": sys.version.split()[0],
            "wheel_sha256": hashlib.sha256(wheel.read_bytes()).hexdigest(),
            "optional": {name: installed[name] for name in sorted(optional)}}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("wheel", type=Path)
    parser.add_argument("profile", choices=["base", *EXTRAS, "mcp,mem0", "all"])
    args = parser.parse_args()
    print(json.dumps(verify(args.wheel, args.profile), sort_keys=True))
