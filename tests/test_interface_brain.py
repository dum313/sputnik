import re
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
INDEX = ROOT / "interface" / "index.html"
SHELL_SCRIPT = ROOT / "interface" / "assets" / "productivity-shell.js"


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _source() -> str:
    return _read(INDEX)


def _static_markup(source: str) -> str:
    """Return only authored HTML; JS template strings are not initial DOM."""
    source = re.sub(r"<script\b[^>]*>.*?</script>", "", source, flags=re.I | re.S)
    return re.sub(r"<style\b[^>]*>.*?</style>", "", source, flags=re.I | re.S)


def _without_templates(markup: str) -> str:
    return re.sub(r"<template\b[^>]*>.*?</template>", "", markup, flags=re.I | re.S)


def test_initial_dom_has_no_active_canvas_hud_or_legacy_reasoning_composer():
    markup = _static_markup(_source())
    active_markup = _without_templates(markup)

    assert '<template id="knowledge-map-visual-template">' in markup
    assert '<canvas data-knowledge-map-canvas' in markup
    assert "<canvas" not in active_markup.lower()
    for obsolete in (
        'class="hud"', 'id="brain-stage"', 'id="brain-art"', 'id="canvas"',
        'id="quick-command-form"', 'id="quick-command"',
        'class="reasoning-rail"', 'data-step="request"', 'data-node=',
    ):
        assert obsolete not in active_markup


def test_lazy_knowledge_map_canvas_fills_its_visual_host():
    source = _source()

    assert "[data-knowledge-map-canvas]{position:absolute;inset:0;width:100%;height:100%" in source
    assert "[data-knowledge-map-canvas]:active{cursor:grabbing}" in source
    assert "#canvas{" not in source


def test_brain_is_absent_from_primary_navigation_and_owner_workflow():
    source = _source()
    shell_start = source.index('id="productivity-shell"')
    shell_end = source.index('<!-- OVERLAY', shell_start)
    primary_shell = source[shell_start:shell_end]
    nav_start = primary_shell.index('id="pf-primary-nav"')
    nav_end = primary_shell.index("</nav>", nav_start)
    primary_nav = primary_shell[nav_start:nav_end]

    assert 'id="brain-stage"' not in primary_shell
    assert 'id="brain-art"' not in primary_shell
    assert 'id="canvas"' not in primary_shell
    assert 'data-node=' not in primary_shell
    assert "brain" not in primary_nav.lower()
    assert "мозг" not in primary_nav.lower()


def test_memory_exposes_knowledge_map_as_a_secondary_lazy_tab():
    script = _read(SHELL_SCRIPT)

    assert '["knowledge-map", "Knowledge Map"]' in script
    assert 'setAttribute("data-memory-tab", id)' in script
    assert "data-knowledge-map-host" in script
    assert 'data-map-state="idle"' in script
    for state in ("loading", "ready", "unavailable", "error"):
        assert state in script
    assert "jarvis:knowledge-map-mounted" in script

    # The public mount is called only by the selected Memory tab flow.
    assert 'button(label, () => activateMemoryTab(id, panel))' in script
    branch_start = script.index('if (tab === "knowledge-map") {', script.index("async function activateMemoryTab"))
    branch_end = script.index("async function mountKnowledgeMap", branch_start)
    assert "await mountKnowledgeMap(host, generation)" in script[branch_start:branch_end]
    assert len(re.findall(r"window\.JarvisKnowledgeMap\.mount\(host\)", script)) == 1


def test_webgl_factory_is_reachable_only_through_memory_knowledge_map_mount():
    source = _source()
    shell = _read(SHELL_SCRIPT)

    assert source.count("new THREE.WebGLRenderer") == 1
    runtime_start = source.index("function createKnowledgeMapRuntime(visual)")
    runtime_end = source.index('document.documentElement.dataset.knowledgeMapRuntime="idle"', runtime_start)
    assert "new THREE.WebGLRenderer" in source[runtime_start:runtime_end]

    registry_start = source.index("window.JarvisKnowledgeMap={", runtime_end)
    registry_end = source.index("function loadKnowledge()", registry_start)
    registry = source[registry_start:registry_end]
    assert 'document.getElementById("knowledge-map-visual-template")' in registry
    assert "cloneNode(true)" in registry
    assert "knowledgeMapRuntime=createKnowledgeMapRuntime(visual)" in registry
    # One definition plus one guarded construction call; no startup factory call.
    assert source.count("createKnowledgeMapRuntime(visual)") == 2
    assert shell.count("window.JarvisKnowledgeMap.mount(host)") == 1


def test_leaving_knowledge_map_disposes_render_loop_timer_and_webgl_context():
    source = _source()
    dispose_start = source.index("function disposeRuntime()")
    dispose_end = source.index("return {", dispose_start)
    dispose = source[dispose_start:dispose_end]

    for marker in (
        "renderActive=false",
        "knowledgeMapMounted=false",
        "cancelAnimationFrame(animationFrame)",
        "clearInterval(knowledgeRefreshTimer)",
        "runtimeEvents.abort()",
        "geometry.dispose?.()",
        "material.dispose?.()",
        "texture.dispose?.()",
        "renderer.dispose()",
        "renderer.forceContextLoss?.()",
        "visual.remove()",
    ):
        assert marker in dispose
    assert 'document.documentElement.dataset.knowledgeMapRuntime="idle"' in dispose
    assert "knowledgeMapRuntime.suspend();" in source
    assert "knowledgeMapRuntime=null;" in source


def test_optional_map_keeps_anatomical_shape_graph_depth_and_adaptive_budget():
    source = _source()
    legacy_script = _read(ROOT / "interface" / "assets" / "neural-command-center.js")

    for marker in (
        "const HVAR=", "const frontal=", "const occipital=", "const temporal=",
        "const cleft=", "shellPoint(side,sy,theta)",
        "const zr=unit(0x9e3779b9)*2-1", ".slice(0,80)",
        'effectiveQuality==="high"?1.35:1.05',
        'effectiveQuality==="eco"?42:33', "now-lastHotspotSync>=66",
        'new CustomEvent("jarvis:knowledge-stats"',
    ):
        assert marker in source
    assert "if(rank<" not in source
    assert '"/api/knowledge-graph"' not in legacy_script

    assert "/assets/jarvis-brain-neural-core-v1.png" in source
    for quality in ("auto", "high", "eco"):
        assert f'data-quality="{quality}"' in source
    for node in ("orkestrator", "issledovatel", "analitik", "kopirayter", "pamyat"):
        assert f"{node}:" in source


def test_memory_tab_generation_prevents_stale_async_result_from_winning_race():
    script = _read(SHELL_SCRIPT)
    start = script.index("async function activateMemoryTab")
    end = script.index("async function renderMemory", start)
    flow = script[start:end]

    assert "const generation = ++state.memoryGeneration" in flow
    assert "generation === state.memoryGeneration" in flow
    assert flow.count("if (!current()) return;") >= 3
    assert "generation !== state.memoryGeneration || !host.isConnected" in flow
    stale_start = flow.index("if (generation !== state.memoryGeneration || !host.isConnected")
    stale_end = flow.index("host.dataset.mapState", stale_start)
    assert "suspend" not in flow[stale_start:stale_end]
    assert 'state.memoryTab === "knowledge-map"' in flow
    assert "window.JarvisKnowledgeMap?.suspend?.();" in flow
    assert 'state.memoryTab !== "knowledge-map"' in flow

    source = _source()
    assert "let knowledgeMapMountEpoch=0" in source
    assert "const mountEpoch=++knowledgeMapMountEpoch" in source
    assert "mountEpoch!==knowledgeMapMountEpoch" in source
    assert "knowledgeMapMountEpoch+=1" in source


def test_progress_polling_exists_only_between_chat_send_and_finally():
    source = _source()
    send_start = source.index("async function send(){")
    send_end = source.index('root.querySelectorAll("[data-chat-mode]")', send_start)
    send = source[send_start:send_end]

    assert "setBusy(true);startProgressPolling();" in send
    assert "finally{controller=null;setBusy(false);stopProgressPolling();" in send
    assert source.count("startProgressPolling();") == 1
    assert source.count("stopProgressPolling();") == 1

    polling_start = source.index("function startProgressPolling()")
    polling_end = source.index("async function syncReasoning(session=reasoningPollSession)", polling_start)
    polling = source[polling_start:polling_end]
    assert "reasoningPollTimer" in polling
    assert "reasoningPollTimer=window.setInterval" in polling
    assert "clearInterval(reasoningPollTimer)" in polling
    assert "reasoningRequestController?.abort()" in polling
    assert "reasoningPollSession+=1" in polling
    assert "setInterval(syncReasoning" not in source
    sync = source[polling_end:source.index('document.querySelectorAll(".reason-step")', polling_end)]
    assert "signal:requestController.signal" in sync
    assert "session!==reasoningPollSession||requestController.signal.aborted" in sync
    assert 'e?.name==="AbortError"' in sync


def test_knowledge_map_mount_is_nonblocking_and_falls_back_without_cross_cleanup():
    source = _source()

    assert 'if(visual.parentElement!==host)host.appendChild(visual)' in source
    assert 'document.documentElement.dataset.knowledgeMapRuntime="loading"' in source
    assert 'document.documentElement.dataset.knowledgeMapRuntime="fallback"' in source
    assert "try{knowledgeMapRuntime=createKnowledgeMapRuntime(visual);}" in source
    assert "loadKnowledge().catch(()=>{});" in source
    assert "await loadKnowledge()" not in source[source.index("return {"):source.index("window.JarvisKnowledgeMap={")]
    assert "knowledgeRequestController?.abort()" in source
    assert "knowledgeRequestSequence+=1" in source
    assert "window.setTimeout(()=>requestController.abort(),4500)" in source
    assert "postMountFrame=requestAnimationFrame" in source
    assert "if(postMountFrame){cancelAnimationFrame(postMountFrame)" in source


def test_transient_map_and_diary_resources_are_released():
    source = _source()

    assert "function disposeTransientSprite(parent,sprite)" in source
    assert "if(sprite.material)sprite.material.dispose()" in source
    assert "URL.revokeObjectURL(diaryPreviewURL)" in source
    assert "if(!renderActive){animationFrame=0;return;}" in source
    assert "if(!document.hidden&&renderActive)loadKnowledge()" in source
