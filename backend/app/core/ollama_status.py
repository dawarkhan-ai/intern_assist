def candidate_hosts() -> list[str]:
    """The ordered list of hosts to try. The configured ``OLLAMA_HOST``
    (when set) always comes first; the well-known defaults follow, so a
    misconfigured host can still be rescued by the fallback."""
    configured = (OLLAMA_HOST or "").strip()
    ordered: list[str] = []
    if configured:
        ordered.append(configured)
    defaults = (
        _CONTAINER_CANDIDATES if _in_container() else _NATIVE_CANDIDATES
    )
    for host in defaults:
        if host not in ordered:
            ordered.append(host)
    # The OTHER environment's defaults too — cheap insurance when the
    # detection is wrong (connection-refused fails in milliseconds).
    for host in _NATIVE_CANDIDATES + _CONTAINER_CANDIDATES:
        if host not in ordered:
            ordered.append(host)
    return ordered
