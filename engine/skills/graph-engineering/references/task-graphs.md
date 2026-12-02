# Task graphs: orchestrating agents
*(The execution half of graph engineering: how work is scheduled, as opposed to what is remembered.)*

This note is EOS's own methodology. The ideas it relies on are long-standing and can be checked
against the sources in [Sources](#sources). It makes no quantitative claim about agent systems;
where EOS has no measurement of its own it says so.

## Contents
- [What a task graph is](#what-a-task-graph-is)
- [Fake edges](#fake-edges)
- [The diamond pattern](#the-diamond-pattern)
- [The stop rule](#the-stop-rule)
- [The human gate](#the-human-gate)
- [Guardrails](#guardrails)
- [Sources](#sources)

## What a task graph is

A node is a job that one agent can own and finish (research one question, write one change,
check one claim). An edge `A -> B` exists only when B needs A's *result* before it can start.
The graph is the plan; agents move through it. A small state record (what was found, what was
decided, what remains) travels with the work and is the only thing nodes share.

A task graph must be acyclic. A cycle is not a plan, it is a loop, and loops are bounded
separately (see [Guardrails](#guardrails)). Acyclic dependency graphs and their ordering are
standard scheduling material (Kahn 1962); workflow engines have used them for years, so the
shape needs no new justification.

## Fake edges

For every "and then" in an existing pipeline, ask whether the next job reads the previous
job's output. If it does not, the edge is fake and the two jobs can run in parallel.
Example: "summarize this file, then check the calendar": the calendar step never reads the
summary. Removing fake edges costs nothing and is the first optimization to try.

## The diamond pattern

```
        ┌─ worker 1 ─┐
plan ───┼─ worker 2 ─┼─→ verify ─→ merge ─→ result
        └─ worker 3 ─┘
```

1. Plan: split the task into pieces that do not read each other's results.
2. Work: run the pieces in parallel, each with its own write scope.
3. Verify: check each result in a separate context from the one that produced it.
4. Merge: one named owner integrates the survivors.

Why verification is separate: the context that produced a result shares its assumptions, so it
tends to confirm them. A verifier with a different question (is it correct, is it current, is
the source real, does the test actually fail without the change) is more likely to find what the
author missed. EOS enforces the part that can be enforced: the quality gate's verdict comes from
an artifact produced by a separate run, not from the author's report.

## The stop rule

Parallelism helps only where work divides. Amdahl's law (1967) states the general limit: the
serial fraction of a job bounds the speedup from adding workers. Coordination also has a cost
that grows with the number of participants (Brooks 1975).

Decision procedure used by EOS:

1. Ask where the work splits into parts that never read each other's results.
2. Split only there. Everything sequential stays with one agent.
3. Give every merge exactly one owner. Findings never merge without one.
4. If the split saves less than the coordination costs (briefing, waiting, reconciling), do not
   split.

More agents is not a strategy. The shape of the work decides. EOS has not published its own
benchmark for the size of the effect, so treat the thresholds above as a discipline, not a
measured result.

## The human gate

The human is a node. Route every irreversible edge (send, publish, delete, deploy, spend)
through explicit approval. Placement rule: put the gate where a mistake is expensive to undo,
not on every step. A gate on everything makes the person the bottleneck; a gate on nothing means
nobody is watching. Judge the result on evidence that does not depend on the agent's own
description of it, such as tests that ran and hashes that match.

## Guardrails

Four caps that keep a graph from becoming an expensive accident:

1. Every loop has a maximum number of rounds.
2. One writer per file: no two jobs change the same artifact.
3. The routing lives in written steps; the model fills the jobs, not the plan.
4. A hard cap on how many agents can be spawned.

## Sources

- A. B. Kahn, "Topological sorting of large networks", *Communications of the ACM* 5(11), 1962:
  ordering of acyclic dependency graphs.
- G. M. Amdahl, "Validity of the single processor approach to achieving large scale computing
  capabilities", *AFIPS Spring Joint Computer Conference*, 1967: the serial fraction bounds
  speedup.
- F. P. Brooks Jr., *The Mythical Man-Month*, Addison-Wesley, 1975: communication overhead grows
  with team size.
- Single-writer and merge-owner rules follow common practice in version control; EOS applies
  them to agent write scopes.
