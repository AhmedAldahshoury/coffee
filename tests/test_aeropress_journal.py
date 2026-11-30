import csv
from datetime import datetime, timezone

import optuna
import pytest
from sqlalchemy import select

from coffee_backend.cli.db import get_cli_db_session
from coffee_backend.core.exceptions import NotFoundError
from coffee_backend.db.models.brew import Brew
from coffee_backend.db.models.member_connection import MemberConnection
from coffee_backend.db.models.user import User
from coffee_backend.schemas.optimisation import SuggestRequest
from coffee_backend.services.aeropress_journal import import_journal
from coffee_backend.services.method_profile_service import seed_method_profiles
from coffee_backend.services.optimisation_service import OptimisationService
from coffee_backend.services.shared_brews import brew_view


def test_aeropress_journal_replay_and_individual_optuna_feedback(test_settings, tmp_path):
    path = tmp_path / "aeropress.data.csv"
    with path.open("w", newline="") as stream:
        csv.writer(stream).writerows(
            [
                [
                    "date",
                    "brand",
                    "coffee amount",
                    "grinder setting",
                    "anti-static water",
                    "temperature",
                    "brewing time",
                    "pressing time",
                    "comments",
                    "failed",
                    "Host",
                    "David",
                    "Guest",
                ],
                ["2024-01-11", "Coffee", 15, 16, 50, 85, 90, 25, "Note\nline", "", 5, 9, 86],
                ["2024-01-12", "Coffee", 25, 16, 50, 85, 180, 75, "", "", 9, 8, ""],
                ["2024-01-13", "Coffee", 15, 16, 50, 85, 90, 25, "", "TRUE", 4, 5, ""],
                ["2024-01-14", "Coffee", "", "", "", "", "", "", "", "", "", "", ""],
            ]
        )
    with get_cli_db_session(test_settings) as db:
        seed_method_profiles(db)
        host = User(email="host@example.com", hashed_password="example")
        guest = User(email="david@example.com", hashed_password="example")
        db.add_all([host, guest])
        db.commit()
        fixes = {(2, "Guest"): "8.6"}
        with pytest.raises(ValueError, match="Score for Guest"):
            import_journal(db, host.email, path, {}, {}, apply=False)
        with pytest.raises(NotFoundError, match="unconnected"):
            import_journal(db, host.email, path, {"David": guest.email}, fixes, apply=False)
        a, b = sorted([host.id, guest.id])
        db.add(
            MemberConnection(
                member_a_id=a,
                member_b_id=b,
                requested_by_id=host.id,
                accepted_at=datetime.now(timezone.utc),
            )
        )
        db.commit()
        mapping = {"Host": host.email, "David": guest.email}
        preview, eligible, created = import_journal(
            db, host.email, path, mapping, fixes, apply=False
        )
        assert eligible == preview.placeholders == 1
        assert created == 0 and not db.scalars(select(Brew)).all()
        assert import_journal(db, host.email, path, {"Host": host.email}, fixes, apply=True)[2] == 3
        assert import_journal(db, host.email, path, mapping, fixes, apply=True)[2] == 0
        assert import_journal(db, host.email, path, mapping, fixes, apply=True)[2] == 0
        brew, outside_profile, failed = db.scalars(select(Brew).order_by(Brew.brewed_at)).all()
        assert outside_profile.parameters["plunge_s"] == 75 and failed.status.value == "failed"
        assert brew.comments == "Note\nline"
        assert brew.parameters["water_g"] == 250 and brew.extra_data["anti_static_water"] == 50
        assert brew.taster_scores == {"Guest": 8.6}
        assert "stir_count" not in brew.parameters
        assert brew_view(brew, guest.id).member_scores == {guest.id: 9}
        assert brew_view(brew, guest.id).taster_scores is None

        opt = OptimisationService(db, test_settings)
        try:
            for viewer, members in [(guest, []), (host, [host.id, guest.id])]:
                suggestion = opt.suggest(
                    viewer.id,
                    SuggestRequest(
                        method_id="aeropress",
                        variant_id="aeropress_inverted",
                        bean_id=brew.bean_id,
                        equipment_id=brew.equipment_id,
                        member_ids=members,
                    ),
                )
                study = optuna.load_study(study_name=suggestion.study_key, storage=opt.storage)
                (observed,) = study.get_trials(states=(optuna.trial.TrialState.COMPLETE,))
                assert observed.params == brew.parameters
                expected = (
                    [9]
                    if not members
                    else [5 if member == host.id else 9 for member in sorted(members)]
                )
                assert observed.values == expected
        finally:
            opt.close()
