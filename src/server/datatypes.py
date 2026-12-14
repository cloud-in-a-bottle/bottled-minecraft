import attr


# Minecraft versions are identified by Mojang's version id, e.g. "1.21.5" or "26w14a".
@attr.s(auto_attribs=True, frozen=True)
class ServerInfo:
    name: str
    version: str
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
    version: str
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


# Mojang's metadata for one version: where its server JAR is and which Java it needs.
@attr.s(auto_attribs=True, frozen=True)
class VersionMeta:
    name: str
    jar_url: str
    jar_sha1: str
    java_version: int


@attr.s(auto_attribs=True, frozen=True)
class JavaRequirement:
    java_version: int
    downloaded: bool


@attr.s(auto_attribs=True, frozen=True)
class RunningState:
    session_id: int
    server: str
    save: str
    version: str
    port: int
    memory_mb: int
    running: bool
    status: str  # "running" | "stopping" | "saving" | "saved" | "crashed"


@attr.s(auto_attribs=True, frozen=True)
class CommandRequest:
    command: str


@attr.s(auto_attribs=True, frozen=True)
class JarUpdate:
    version: str
    mod_loader: str
    mod_loader_version: str


@attr.s(auto_attribs=True, frozen=True)
class ServerPerfStats:
    pid: int
    cpu_percent: float
    memory_mb: float
    uptime_seconds: float
