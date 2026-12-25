import random

import pytest

from simulation.policies import POPULATIONS, Arrival, arrivals_for, simulate
from simulation.simulator import MatchmakingSimulator


@pytest.mark.parametrize("population", sorted(POPULATIONS))
def test_same_seed_gives_every_policy_the_same_players(population):
    assert arrivals_for(population, seed=3) == arrivals_for(population, seed=3)
    assert arrivals_for(population, seed=3) != arrivals_for(population, seed=4)


def test_simulation_measures_wait_gap_and_forced_matches():
    arrivals = [Arrival(0.0, 1000.0), Arrival(0.0, 1050.0), Arrival(0.0, 1000.0), Arrival(5.0, 3000.0)]

    result = simulate(arrivals, "fixed", duration=30)

    assert sorted(result.waits) == [0.0, 0.0, 15.0, 20.0]
    assert sorted(result.rating_gaps) == [50.0, 2000.0]
    assert result.forced_matches == 1
    assert result.unmatched == 0


def test_simulation_counts_players_left_without_a_match():
    assert simulate([Arrival(0.0, 1000.0)], "adaptive", duration=30).unmatched == 1


def test_original_simulator_runs():
    random.seed(1)
    simulator = MatchmakingSimulator(arrival_rate_per_second=1, simulation_duration_seconds=60)

    simulator.run()

    assert simulator.summary()["matches_formed"] > 0
