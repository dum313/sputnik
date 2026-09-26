# -*- coding: utf-8 -*-
"""Единая роль Джарвиса не должна снова сужаться до новостроек."""

import agents
import app
import identity


def test_universal_identity_is_used_in_chat_and_agents(monkeypatch):
    assert "универсальный личный агент" in identity.UNIVERSAL_AGENT_ROLE
    assert "не ограничение" in identity.UNIVERSAL_AGENT_ROLE
    assert identity.UNIVERSAL_AGENT_ROLE in app.CHAT_ROLE

    monkeypatch.setattr(agents.config, "MODE", "offline")
    monkeypatch.setattr(agents.config, "FAST_MODE", True)
    active = agents.get_active_agents()

    assert identity.UNIVERSAL_AGENT_ROLE in active[0]["role"]
    assert identity.UNIVERSAL_AGENT_ROLE in active[1]["role"]

