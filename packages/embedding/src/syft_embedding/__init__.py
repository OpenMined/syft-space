"""The embedding service: one model behind an OpenAI-shaped HTTP API.

A service in its own right. It talks to a Syft Space over HTTP and must never
import ``syft_space``.
"""
