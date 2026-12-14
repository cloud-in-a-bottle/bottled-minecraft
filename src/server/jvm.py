import shlex

_HEAP_MAX_PREFIXES = ("-Xmx", "-XX:MaxHeapSize")
FLAGS_PRESETS = ("none", "aikar", "custom")


def parse_jvm_args(raw: str) -> list[str]:
    """Tokenize user-supplied JVM args, splitting on whitespace/newlines and honoring quotes."""
    return shlex.split(raw)


def heap_flags(memory_mb: int, jvm_args: list[str]) -> list[str]:
    """Return -Xmx/-Xms from memory_mb, or [] when memory_mb <= 0 or jvm_args already sets a max heap."""
    if memory_mb <= 0 or any(a.startswith(_HEAP_MAX_PREFIXES) for a in jvm_args):
        return []
    return [f"-Xmx{memory_mb}M", f"-Xms{memory_mb}M"]


def aikar_flags(memory_mb: int) -> list[str]:
    """Aikar's G1GC flags (https://docs.papermc.io/paper/aikars-flags), sized for memory_mb. Includes -Xms/-Xmx."""
    flags = [
        f"-Xms{memory_mb}M",
        f"-Xmx{memory_mb}M",
        "-XX:+UseG1GC",
        "-XX:+ParallelRefProcEnabled",
        "-XX:MaxGCPauseMillis=200",
        "-XX:+UnlockExperimentalVMOptions",
        "-XX:+DisableExplicitGC",
        "-XX:+AlwaysPreTouch",
        "-XX:G1HeapWastePercent=5",
        "-XX:G1MixedGCCountTarget=4",
        "-XX:G1MixedGCLiveThresholdPercent=90",
        "-XX:G1RSetUpdatingPauseTimePercent=5",
        "-XX:SurvivorRatio=32",
        "-XX:+PerfDisableSharedMem",
        "-XX:MaxTenuringThreshold=1",
        "-Dusing.aikars.flags=https://mcflags.emc.gs",
        "-Daikars.new.flags=true",
    ]
    # Aikar's guide switches to a larger young generation and region size at 12 GB and above.
    if memory_mb >= 12 * 1024:
        flags += [
            "-XX:G1NewSizePercent=40",
            "-XX:G1MaxNewSizePercent=50",
            "-XX:G1HeapRegionSize=16M",
            "-XX:G1ReservePercent=15",
            "-XX:InitiatingHeapOccupancyPercent=20",
        ]
    else:
        flags += [
            "-XX:G1NewSizePercent=30",
            "-XX:G1MaxNewSizePercent=40",
            "-XX:G1HeapRegionSize=8M",
            "-XX:G1ReservePercent=20",
            "-XX:InitiatingHeapOccupancyPercent=15",
        ]
    return flags


def effective_jvm_args(memory_mb: int, jvm_args: str, flags_preset: str) -> list[str]:
    """Resolve a server's launch settings into the JVM args passed to the process.

    "aikar" generates Aikar's flags from memory_mb. "custom" uses the user's jvm_args verbatim. "none" uses no
    extra args, so heap_flags() sizes the heap from memory_mb. heap_flags() stays out of the way whenever the args
    already set a max heap.
    """
    if flags_preset not in FLAGS_PRESETS:
        raise ValueError(f"Unknown flags preset: {flags_preset!r}")
    if flags_preset == "aikar":
        return aikar_flags(memory_mb)
    if flags_preset == "custom":
        return parse_jvm_args(jvm_args)
    return []
