"""Preenche modelos recomendados somente após consultar o catálogo do gateway configurado."""

import re

import config
import model_catalog


# Matched as the last path/dot segment of the catalog id. The Foundry route answers Claude models only on the Anthropic
# messages API, which this client does not speak, so every chat role takes the GPT 6 Luna chat model; it has not been
# measured on these roles.
_CHOICES = {
    "router_model": ("chat", "gpt-6-luna"),
    "scope_model": ("chat", "gpt-6-luna"),
    "scout_model": ("chat", "gpt-6-luna"),
    "research_model": ("chat", "gpt-6-luna"),
    "docs_model": ("chat", "gpt-6-luna"),
    "embedding_model": ("embedding", "text-embedding-3-small"),
    "rerank_model": ("rerank", "rerank-3-5"),
}
RECOMMENDED_MODELS = {role: _CHOICES[role] for role in config.MODEL_ROLES}
CHAT_PROVIDER = "foundry"


def _route(model_id):
    return re.split(r"[/.:]", model_id)[0].lower()


def _route_rank(model_id):
    """Foundry first, Bedrock last; used only for the roles that have no Foundry model."""
    route = _route(model_id)
    return 0 if route == CHAT_PROVIDER else 2 if route.startswith("bedrock") else 1


def _matching(catalog, name, mode="chat"):
    """The catalog id that serves `name`. Chat roles accept the Foundry route only: no other provider is a fallback."""
    candidates = (found for found in sorted(catalog, key=lambda found: (_route_rank(found), found))
                  if mode != "chat" or _route(found) == CHAT_PROVIDER)
    return next((model_id for model_id in candidates
                 if re.split(r"[/.:]", model_id)[-1] == name
                 or model_id.endswith(("/" + name, "." + name)) or model_id == name), None)


def ensure_recommended_models(key_ready):
    """Preenche só campos vazios e só com IDs presentes no catálogo permitido.

    Retorna os campos ainda vazios e uma explicação curta para a tela de setup/tray.
    Um arquivo corrompido ou uma seleção manual nunca é substituído.
    """
    corrupted = config.corrupted_reason()
    if corrupted:
        return {"status": "config_corrupt", "missing": list(RECOMMENDED_MODELS),
                "message": corrupted}

    cfg = config.load_config()
    missing = [field for field in RECOMMENDED_MODELS if not cfg.get(field)]
    if not key_ready:
        return {"status": "needs_key", "missing": missing,
                "message": "Model gateway unavailable; check the base URL and the API key."}
    if not missing:
        return {"status": "ready", "missing": [], "message": "Models configured."}

    try:
        available = {mode: set(model_catalog.list_models(mode)) for mode in
                     {RECOMMENDED_MODELS[field][0] for field in missing}}
    except Exception:
        return {"status": "catalog_unavailable", "missing": missing,
                "message": "Catalog unavailable. Check the base URL, the API key and the connection to the gateway."}

    choices = {field: found for field in missing
               for mode, name in [RECOMMENDED_MODELS[field]]
               for found in [_matching(available[mode], name, mode)] if found}
    if choices:
        def fill_empty(current):
            for field, model_id in choices.items():
                if not current.get(field):
                    current[field] = model_id

        try:
            cfg = config.update_config(fill_empty)
        except (config.ConfigCorruptedError, OSError):
            return {"status": "config_corrupt", "missing": missing,
                    "message": "Could not save the configuration. Open Smart Tool to check the file."}

    missing = [field for field in RECOMMENDED_MODELS if not cfg.get(field)]
    if missing:
        return {"status": "needs_models", "missing": missing,
                "message": "Some recommended models are not in this gateway's catalog. Choose them in the settings."}
    return {"status": "ready", "missing": [], "message": "Recommended models configured."}
