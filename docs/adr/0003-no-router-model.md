# ADR 0003: No separate routing model in the first release

- Status: accepted
- Date: 2026-12-30

## Context

A small classifier (Clef-flash) could route messages before the main model, to save quota.

## Evidence

40/48 correct. At a confidence cut-off of 0.8 it kept only 26 of 48 messages. Messages that need an action still need the main model to extract arguments, and two stages compound errors.

## Decision

Commands and buttons bypass the model entirely; all free text goes to the main model. Revisit if real traces show a large share of messages that a router could fully answer and the quota becomes the binding constraint.
