import attr


# Minecraft versions are identified by their integer data version wherever possible, not the "1.21.5" string.
@attr.s(auto_attribs=True, frozen=True)
class ServerInfo:
    name: str
    version: int
    port: int
    mod_loader: str = "vanilla"
    mod_loader_version: str = ""
    memory_mb: int = 2048
    jvm_args: str = ""
    flags_preset: str = "none"
    last_save: str = ""


@attr.s(auto_attribs=True, frozen=True)
class CreateServerRequest:
    name: str
    version: int
    port: int = 0  # 0 picks the next free port
    mod_loader: str = "vanilla"
    mod_loader_version: str = ""


# Persisted per server. flags_preset is one of FLAGS_PRESETS in jvm.py: "none" launches with just -Xmx/-Xms from
# memory_mb, "aikar" generates Aikar's flags from memory_mb, "custom" passes jvm_args verbatim.
@attr.s(auto_attribs=True, frozen=True)
class LaunchSettings:
    memory_mb: int = 2048
    jvm_args: str = ""
    flags_preset: str = "none"


@attr.s(auto_attribs=True, frozen=True)
class SaveInfo:
    name: str
    generated: bool  # level.dat exists on disk; otherwise Minecraft generates the world on first start


@attr.s(auto_attribs=True, frozen=True)
class SaveRequest:
    name: str


@attr.s(auto_attribs=True, frozen=True)
class StartRequest:
    save: str


@attr.s(auto_attribs=True, frozen=True)
class JavaRequirement:
    java_version: int
    downloaded: bool


@attr.s(auto_attribs=True, frozen=True)
class RunningState:
    session_id: int
    server: str
    save: str
    version: int
    port: int
    memory_mb: int
    running: bool
    status: str  # "running" | "stopping" | "saving" | "saved" | "crashed"


@attr.s(auto_attribs=True, frozen=True)
class CommandRequest:
    command: str


@attr.s(auto_attribs=True, frozen=True)
class JarUpdate:
    version: int
    mod_loader: str
    mod_loader_version: str


@attr.s(auto_attribs=True, frozen=True)
class ServerPerfStats:
    pid: int
    cpu_percent: float
    memory_mb: float
    uptime_seconds: float
