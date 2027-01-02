#!/usr/bin/env python
# -*- coding: utf-8 -*-

"""Optional supermemory adapter for LightAgent's MemoryProtocol.

Each LightAgent user gets one supermemory namespace. Importing this module
needs no SDK and makes no network call. See docs/supermemory_memory_adapter.md.
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable
from uuid import uuid4

logger = logging.getLogger(__name__)

_NAMESPACE = re.compile(r"[a-zA-Z0-9:-]{1,80}")
_BUCKET = re.compile(r"[a-z0-9_-]{1,64}")
_HASH_PREFIX = "lightagent-sha256-"
_ANONYMOUS_USERS = {"", "none", "null", "undefined", "default_user"}
_OWN_LABELS = {"user_id", "source", "scope", "agent_name", "attribution_source"}


def connect() -> Any:
    """Create a supermemory client from the saved browser sign-in, or else from ``SUPERMEMORY_API_KEY``."""
    from supermemory import Supermemory

    try:
        from . import supermemory_sign_in as sign_in
    except ImportError:
        import supermemory_sign_in as sign_in

    key = sign_in.access_token if sign_in.is_signed_in() else os.environ.get("SUPERMEMORY_API_KEY")
    if not key:
        raise sign_in.SignInError(f"{sign_in.SIGN_IN_AGAIN} You can also set SUPERMEMORY_API_KEY.")
    return Supermemory(api_key=key, timeout=5, max_retries=0)


class SupermemoryMemoryAdapter:
    """Give every LightAgent user a separate supermemory namespace."""

    def __init__(
            self,
            client: Any = None,
            *,
            mode: str = "full",
            buckets: dict[str, str] | None = None,
            profile_limit: int = 20,
            filter: dict[str, Any] | None = None,
            agent_name: str | None = None,
            search_mode: str = "memories",
            limit: int = 5,
            threshold: float | None = None,
            rerank: bool = False,
            rewrite_query: bool | None = None,
            metadata: dict[str, Any] | None = None,
            supporting_context: str | None = None,
            dreaming: str = "dynamic",
            on_error: str = "continue",
    ):
        """
        :param client: A supermemory client. If omitted, ``connect`` creates one.
        :param mode: ``profile`` recalls what is known about the user, ``query`` searches with the
            user's message, and ``full`` does both.
        :param buckets: Named profile sections and what belongs in each, such as
            ``{"style": "How this user likes answers"}``. Names use lowercase letters, numbers, - and _.
        :param profile_limit: Most facts to return from each part of the profile, buckets included.
        :param filter: A supermemory filter that recalled memories must also match.
        :param agent_name: Recall only what this agent saved. If omitted, a user's memory is shared by
            all agents that use the same user id.
        :param search_mode: ``memories`` for learned facts, ``chunks`` for original text, ``hybrid`` for both.
        :param limit: Most search results to return, from 1 to 100.
        :param threshold: Lowest similarity to return, from 0 to 1.
        :param rerank: Sort results by relevance a second time.
        :param rewrite_query: Clarify vague messages before searching.
        :param metadata: Labels added to everything saved, for use in ``filter``. The adapter sets
            user_id, source, scope and agent_name itself.
        :param supporting_context: What the app is and what is worth remembering.
        :param dreaming: ``dynamic`` learns from related messages together, ``instant`` from each one right away.
        :param on_error: ``continue`` answers without memory when supermemory fails, ``raise`` stops the run.
        """
        self._require_choice("mode", mode, {"profile", "query", "full"})
        self._require_choice("search_mode", search_mode, {"memories", "chunks", "hybrid"})
        self._require_choice("on_error", on_error, {"continue", "raise"})
        self._require_choice("dreaming", dreaming, {"dynamic", "instant"})
        for bucket in buckets or {}:
            if not _BUCKET.fullmatch(bucket) or bucket in {"static", "dynamic"}:
                raise ValueError(f"Bucket name {bucket!r} must use lowercase letters, numbers, - and _")
        if reserved := _OWN_LABELS & set(metadata or {}):
            raise ValueError(f"metadata can't set {', '.join(sorted(reserved))}")
        self.client = connect() if client is None else client
        self.mode = mode
        self.buckets = dict(buckets or {})
        self.profile_limit = profile_limit
        self.filter = filter
        self.agent_name = agent_name
        self.metadata = dict(metadata or {})
        self.on_error = on_error
        self._search_options = self._without_none({
            "search_mode": search_mode,
            "limit": limit,
            "threshold": threshold,
            "rerank": "order" if rerank else None,
            "rewrite_query": rewrite_query,
        })
        self._save_options = self._without_none({
            "supporting_context": supporting_context,
            "dreaming": dreaming,
        })
        self._with_buckets: set[str] = set()

    def store(self, data: str, user_id: str, metadata: dict[str, Any] | None = None) -> dict[str, Any]:
        """Save one message in the user's namespace."""
        user = self._user(user_id)
        namespace = self.namespace_for(user)
        labels = {"source": "user", "scope": "user", "agent_name": self.agent_name}
        labels.update(self.metadata)
        labels.update(metadata or {})
        if labels.setdefault("user_id", user) != user:
            raise ValueError("metadata names a different owner than user_id")
        saved = None
        if str(data).strip():
            saved = self._attempt(lambda: self.client.add(
                namespace,
                content=data,
                metadata=self._without_none(labels),
                **self._save_options,
            ))
        if saved is None:
            return {"stored": False, "user_id": user, "namespace": namespace}
        self._set_buckets(namespace)
        return {"stored": True, "user_id": user, "namespace": namespace, "document_id": saved.id}

    def retrieve(self, query: str, user_id: str) -> dict[str, list[dict[str, Any]]]:
        """Return what supermemory knows about this user, and nothing about anyone else."""
        user = self._user(user_id)
        namespace = self.namespace_for(user)
        lookups = []
        if self.mode != "query":
            lookups.append(lambda: self._profile(namespace, user))
        if self.mode != "profile" and str(query).strip():
            lookups.append(lambda: self._search(namespace, user, str(query)))
        with ThreadPoolExecutor(max_workers=2) as pool:
            found = [item for items in pool.map(self._attempt, lookups) for item in items or []]
        merged: dict[str, dict[str, Any]] = {}
        for item in found:
            known = merged.get(item["id"], item)
            merged[item["id"]] = {
                **item, "memory": known["memory"], "metadata": {**known["metadata"], **item["metadata"]},
            }
        return {"results": list(merged.values())}

    def forget(self, user_id: str, memory_ids: list[str]) -> int:
        """Forget single learned facts by the ids that ``retrieve`` returns."""
        namespace = self.namespace_for(user_id)
        return self.client.memories.forget(namespace, ids=memory_ids).count

    def delete_user(self, user_id: str) -> bool:
        """Delete everything saved for one user. Returns False if there was nothing to delete.

        Pass the same id as LightAgent, such as ``agent.memory_policy.scoped_user_id("maya")``.
        """
        namespace = self.namespace_for(user_id)
        try:
            self.client.namespaces.delete(namespace)
        except Exception as error:
            if getattr(error, "status_code", None) == 404:
                return False
            raise
        self._with_buckets.discard(namespace)
        return True

    @classmethod
    def namespace_for(cls, user_id: str) -> str:
        """Return the one namespace that holds this user's memory."""
        user = cls._user(user_id)
        if _NAMESPACE.fullmatch(user) and not user.startswith(_HASH_PREFIX):
            return user
        return _HASH_PREFIX + hashlib.sha256(user.encode("utf-8")).hexdigest()

    @staticmethod
    def _user(user_id: Any) -> str:
        user = "" if user_id is None else str(user_id)
        visible = "".join(character for character in user if character.isprintable())
        if visible.rsplit(":", 1)[-1].strip().casefold() in _ANONYMOUS_USERS:
            raise ValueError("supermemory needs the signed-in user's id: pass user_id to agent.run()")
        return user

    def _search(self, namespace: str, user: str, query: str) -> list[dict[str, Any]]:
        response = self.client.search(
            namespace,
            query=query,
            filter=self._filter({"user_id": user, "agent_name": self.agent_name}),
            **self._search_options,
        )
        items = []
        for result in response.results:
            labels = dict(result.metadata or {})
            text = result.memory or result.chunk
            if text and labels.get("user_id") == user:
                labels["attribution_source"] = "memory_label"
                items.append(self._item(text, user, labels, result.id, result.similarity))
        return items

    def _profile(self, namespace: str, user: str) -> list[dict[str, Any]]:
        labels = self._without_none({
            "user_id": user,
            "source": "user",
            "scope": "user",
            "agent_name": self.agent_name,
        })
        options = {"buckets": list(self.buckets)} if self.buckets else {}
        profile = self.client.profile(namespace, filter=self._filter(labels), **options).profile
        labels["attribution_source"] = "user_namespace"
        facts: dict[str, dict[str, Any]] = {}
        for bucket in self.buckets:
            for fact in profile.buckets.get(bucket, [])[:self.profile_limit]:
                item = self._item(f"{bucket}: {fact.memory}", user, {**labels, "bucket": bucket}, fact.id)
                facts.setdefault(fact.id, item)
        for fact in [*profile.static[:self.profile_limit], *profile.dynamic[:self.profile_limit]]:
            facts.setdefault(fact.id, self._item(fact.memory, user, labels, fact.id))
        return list(facts.values())

    def _filter(self, labels: dict[str, Any]) -> dict[str, Any]:
        operands = [
            {"field": field, "operator": "eq", "value": value}
            for field, value in self._without_none(labels).items()
        ]
        if self.filter:
            operands.append(self.filter)
        return {"operator": "and", "operands": operands}

    def _set_buckets(self, namespace: str) -> None:
        if not self.buckets or namespace in self._with_buckets:
            return
        try:
            self.client.profiles.set_buckets(namespace, buckets=self.buckets)
        except Exception as error:
            if getattr(error, "status_code", None) != 409:
                logger.warning("Could not set the profile buckets: %s", self._reason(error))
                return
            logger.warning("No profile buckets were added: one of the names is already used by your organization")
        self._with_buckets.add(namespace)

    def _attempt(self, request: Callable[[], Any]) -> Any:
        try:
            return request()
        except Exception as error:
            if self.on_error == "raise":
                raise
            logger.warning("Continuing without supermemory: %s", self._reason(error))
            return None

    @staticmethod
    def _reason(error: Exception) -> str:
        """Describe an error without its message, which can repeat what the user wrote."""
        status = getattr(error, "status_code", None)
        return f"{type(error).__name__} (HTTP {status})" if status else type(error).__name__

    @staticmethod
    def _item(text: str, user: str, labels: dict[str, Any], memory_id: str,
              score: float | None = None) -> dict[str, Any]:
        item = {"id": memory_id, "memory": f"- {' '.join(text.split())}", "user_id": user, "metadata": labels}
        if score is not None:
            item["score"] = score
        return item

    @staticmethod
    def _without_none(values: dict[str, Any]) -> dict[str, Any]:
        return {key: value for key, value in values.items() if value is not None}

    @staticmethod
    def _require_choice(name: str, value: Any, choices: set[str]) -> None:
        if value not in choices:
            raise ValueError(f"{name} must be one of {', '.join(sorted(choices))}")


def build_agent(memory: SupermemoryMemoryAdapter, *, namespace: str = "demo", **options: Any) -> Any:
    """Create an agent that drops any memory without a matching owner."""
    from LightAgent import LightAgent, MemoryPolicy

    settings = {
        "name": memory.agent_name or "lightagent",
        "role": "You are a helpful assistant that remembers each user.",
        "model": "gpt-4.1",
        "api_key": "your_model_api_key",
        "base_url": "your_model_base_url",
    }
    return LightAgent(
        **{**settings, **options},
        memory=memory,
        memory_policy=MemoryPolicy(
            namespace=namespace,
            allow_unattributed_results=False,
            allowed_sources=("user",),
            allowed_scopes=("user",),
        ),
    )


def live_check(timeout: float = 180) -> None:
    """Save, recall and delete for two throwaway users on the real service."""
    memory = SupermemoryMemoryAdapter(
        buckets={"style": "How this user likes answers"},
        dreaming="instant",
        on_error="raise",
    )
    run = f"lightagent-check-{uuid4().hex[:8]}"
    messages = {
        f"{run}:maya": "I am vegetarian and I like short answers.",
        f"{run}:omar": "I am allergic to peanuts and I like long answers.",
    }
    maya, omar = messages

    def recall(user: str) -> str:
        results = memory.retrieve("What food and answers do I like?", user)["results"]
        return " ".join(item["memory"].lower() for item in results)

    def check(name: str, passed: bool) -> None:
        print(f"{'ok' if passed else 'FAILED'}  {name}")
        if not passed:
            raise SystemExit(1)

    try:
        for user, message in messages.items():
            memory.store(message, user)
        deadline = time.monotonic() + timeout
        while not ("vegetarian" in recall(maya) and "peanut" in recall(omar)):
            if time.monotonic() > deadline:
                raise SystemExit("Timed out waiting for the memories to be ready")
            time.sleep(3)
        check("each user gets their own memories", True)
        check("Maya never sees Omar's", "peanut" not in recall(maya))
        check("Omar never sees Maya's", "vegetarian" not in recall(omar))
        check("deleting Maya reports success", memory.delete_user(maya))
        check("Maya's memories are gone", recall(maya) == "")
        check("Omar's memories are still there", "peanut" in recall(omar))
    finally:
        for user in messages:
            memory.delete_user(user)


if __name__ == "__main__":
    live_check()
