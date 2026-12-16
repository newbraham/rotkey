from dataclasses import dataclass


@dataclass
class PlanningWork:
    """Accumulate search work across calls, including discarded candidates."""

    searches: int = 0
    targets: int = 0
    radix_trials: int = 0
    swap_layers: int = 0
    bfs_edges: int = 0
    tree_edges: int = 0
    tree_visits: int = 0
