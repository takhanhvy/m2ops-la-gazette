"""Tests unitaires de l'alerte et des métriques (sans base)."""

import json
from datetime import UTC, datetime

import httpx

from gazette import controles

C = controles.Controle("aucun_titre_vide", "Aucun titre vide", "SELECT 0, NULL", 0)


def resultat(ok, valeur=0.0, detail=""):
    return controles.Resultat(C, valeur, detail, ok)


def test_a_signaler_seulement_les_changements():
    assert controles.a_signaler([resultat(False)], {}) == ([resultat(False)], [])
    assert controles.a_signaler([resultat(False)], {"aucun_titre_vide": False}) == ([], [])
    assert controles.a_signaler([resultat(True)], {"aucun_titre_vide": False}) == (
        [],
        [resultat(True)],
    )


def test_message_alerte_lisible_et_borne():
    texte = controles.message_alerte([resultat(False, 3, "a1, a2, a3")], [])
    assert "aucun_titre_vide" in texte and "Mesuré 3, attendu ≤ 0" in texte
    assert len(controles.message_alerte([resultat(False, 1, "x" * 5000)] * 20, [])) <= 1900


def test_envoyer_discord_poste_le_message():
    recues = []

    def serveur(requete: httpx.Request) -> httpx.Response:
        recues.append(json.loads(requete.content))
        return httpx.Response(204)

    with httpx.Client(transport=httpx.MockTransport(serveur)) as client:
        controles.envoyer_discord("https://discord.test/api/webhooks/1/abc", "coucou", client)
    assert recues == [{"content": "coucou", "username": "La gazette"}]


def test_metriques_format_prometheus():
    texte = controles.metriques_prometheus(
        [resultat(False, 2)],
        {"rejetes_par_source": {'L\'Est "Républicain"': 3}},
        datetime(2026, 12, 16, tzinfo=UTC),
    )
    assert 'gazette_qualite_controle_ok{controle="aucun_titre_vide"} 0' in texte
    assert 'gazette_nettoyage_rejetes_24h{source="L\'Est \\"Républicain\\""} 3' in texte
    assert texte.endswith("gazette_qualite_derniere_verification_timestamp_seconds 1797379200\n")
