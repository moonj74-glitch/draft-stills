from test_attack_retry_write import order, home  # noqa: F401


def test_changed_shot_cannot_inherit_another_shots_picture(order):
    run, calls = order
    assert run("A/B", "forest") == 0
    # Both names become 001_A_B.png. The first manifest identifies A/B.
    assert run("A B", "ocean") != 0, "reported success with the forest still"
    assert len(calls) == 1


def test_the_same_shot_is_still_skipped_and_an_old_record_is_kept(order, tmp_path):
    run, calls = order
    assert run("A/B", "forest") == 0 and run("A/B", "forest") == 0
    assert len(calls) == 1 and (tmp_path / "out" / "run-manifest-1.json").exists()


def test_a_picture_cut_off_while_saving_is_kept_and_not_ordered_again(order, tmp_path, monkeypatch):
    from draft_stills import cli
    run, calls = order
    with monkeypatch.context() as m:
        m.setattr(cli, "_move_new", lambda *a: (_ for _ in ()).throw(OSError("made-up disk failure")))
        try:
            run()
        except OSError:
            pass  # the record could not be written either
    assert list((tmp_path / "out").glob("*.png.*.tmp"))
    run()
    assert len(calls) == 1
