"""Jinius Guard: pre-payment invoice verification.

Payment decisions are made by deterministic rules (guard.risk). No LLM takes part in the decision.

Design highlight: every verdict is reproducible and auditable. The same invoice and the same
data always produce the same level, score and explanation, which is exactly the property a
bank needs before money moves.
"""
