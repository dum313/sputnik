from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
INDEX = ROOT / "interface" / "index.html"
COMMAND_CENTER = ROOT / "interface" / "assets" / "neural-command-center.js"


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _panel_source() -> str:
    source = _read(INDEX)
    start = source.index("function openFirstTouchPanel()")
    end = source.index("\n\nconst PANELS=", start)
    return source[start:end]


def test_first_touch_is_scoped_to_estate_context_and_command_palette():
    script = _read(COMMAND_CENTER)

    estate_start = script.index("estate: {")
    estate_end = script.index("\n    },", estate_start)
    estate = script[estate_start:estate_end]

    assert '["touch", "01", "Первое касание", "черновики и отправка"]' in estate
    assert '{ panel: "touch", icon: "ПК", label: "Первое касание"' in script
    assert '["touch", "01"' not in script[script.index("personal: {"):estate_start]


def test_first_touch_panel_uses_the_dedicated_api_contract():
    source = _panel_source()

    assert 'api("/api/first-touch")' in source
    assert 'api("/api/first-touch/candidates")' in source
    assert 'api("/api/first-touch/drafts","POST",{client_ids:[clientId(selected)],channel:channelSelect.value,instruction:""})' in source
    assert '"PATCH",{message:messageInput.value}' in source
    assert '"/consent","POST",{granted:true,source:consentSource.value.trim(),granted_at:consentDate.value,business_name:consentBusiness.value.trim(),consent_text_version:consentVersion.value.trim()}' in source
    assert '"/approve","POST")' in source
    assert "ActionCenter.queue(" not in source


def test_first_touch_shows_exact_draft_and_requires_existing_confirmation_center():
    source = _panel_source()

    for element_id in (
        "touch-channel-status",
        "touch-candidates",
        "touch-message",
        "touch-client-blockers",
        "touch-draft-blockers",
        "touch-consent-confirmed",
        "touch-consent-source",
        "touch-consent-date",
        "touch-consent-business",
        "touch-consent-version",
        "touch-approve",
    ):
        assert f'id="{element_id}"' in source

    assert "messageInput.value=draftMessage(draft)" in source
    assert "if(!data.requires_confirmation||!data.action)" in source
    assert "await ActionCenter.refreshBadge();" in source
    assert "PANELS.actions();" in source


def test_first_touch_renders_server_data_with_safe_dom_nodes():
    source = _panel_source()

    assert "element.textContent=String(text)" in source
    assert "listNode.replaceChildren()" in source
    assert "target.replaceChildren()" in source
    assert "selectedName.textContent=clientName(item)" in source
    assert ".innerHTML" not in source


def test_touch_panel_is_registered_before_clients_panel():
    source = _read(INDEX)

    assert "touch(){ openFirstTouchPanel(); }" in source
    assert source.index("touch(){ openFirstTouchPanel(); }") < source.index('cli(){ openSheet("Клиенты"')
