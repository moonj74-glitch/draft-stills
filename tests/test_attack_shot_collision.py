from test_attack_retry_write import order, home  # noqa: F401


def test_changed_shot_cannot_inherit_another_shots_picture(order):
    run, calls = order
    assert run("A/B", "forest") == 0
    # Both names become 001_A_B.png. The first manifest identifies A/B.
    assert run("A B", "ocean") != 0, "reported success with the forest still"
    assert len(calls) == 1
