# ADR 0001: Python domain core in a Durable Object, TypeScript gateway

- Status: accepted
- Date: 2026-12-30

## Context

The domain logic benefits from Python and Pydantic: tool schemas, validation and tests. The Workers Free plan limits a Worker invocation to 10 ms of CPU. A minimal Python Worker measured 8 to 22 ms at start-up, which is too close to that limit for a webhook entry point.

## Decision

A TypeScript Worker receives webhooks and hands each update to a per-user Python Durable Object over RPC. The Durable Object does all model calls, validation and storage.

## Evidence

In the lab on the Free plan: 200/200 plain turns and 20/20 full agent turns in the Durable Object, with Python calling Workers AI and validating tool calls itself. CPU median was 5 ms and the highest 52 ms, with no CPU or memory errors. The first call after deploying took 1.0 s.

## Consequences

Two Workers to deploy. The domain layer stays portable (`atlas.py` has no platform imports), so moving to another host means rewriting only `entry.py`.
