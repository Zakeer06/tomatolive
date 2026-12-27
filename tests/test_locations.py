"""Rider location ingestion, Redis GEO search, and 60-second offline detection tests."""

from datetime import datetime, timedelta, timezone
import uuid

from app.models.location import RiderLocation
from app.models.rider import Rider
from app.services.location_service import (
    find_nearby_eligible_riders,
    mark_stale_riders_offline,
)
from tests.conftest import create_eval_actors


def test_location_update_validation_and_selective_persistence(client, db_session):
    actors = create_eval_actors(client, riders=2, restaurants=1, customers=1)
    r1 = actors["riders"][0]
    r2 = actors["riders"][1]

    # Rider cannot update another rider's location
    forbidden = client.post(
        f"/api/riders/{r2['id']}/location",
        headers={"Authorization": f"Bearer {r1['token']}"},
        json={"lat": 17.39, "lng": 78.49},
    )
    assert forbidden.status_code == 403

    # Invalid coordinates rejected
    bad_coords = client.post(
        f"/api/riders/{r1['id']}/location",
        headers={"Authorization": f"Bearer {r1['token']}"},
        json={"lat": 95.0, "lng": 78.49},
    )
    assert bad_coords.status_code == 422

    # Repeated small pings within 5s should NOT create a DB row per ping
    for i in range(5):
        resp = client.post(
            f"/api/riders/{r1['id']}/location",
            headers={"Authorization": f"Bearer {r1['token']}"},
            json={"lat": 17.3850 + i * 0.00001, "lng": 78.4867},
        )
        assert resp.status_code == 200
        assert resp.json()["is_online"] is True

    checkpoints = (
        db_session.query(RiderLocation)
        .filter(RiderLocation.rider_id == uuid.UUID(r1["id"]))
        .count()
    )
    assert checkpoints == 1


def test_rider_offline_after_60_seconds_and_nearby_exclusion(client, db_session):
    actors = create_eval_actors(client, riders=2, restaurants=1, customers=1)
    r1_id = uuid.UUID(actors["riders"][0]["id"])
    r2_id = uuid.UUID(actors["riders"][1]["id"])

    # Age r1's last_seen past 60 seconds
    r1 = db_session.get(Rider, r1_id)
    r1.last_seen = datetime.now(timezone.utc) - timedelta(seconds=75)
    db_session.commit()

    marked = mark_stale_riders_offline(db_session)
    assert marked == 1

    db_session.expire_all()
    assert db_session.get(Rider, r1_id).is_online is False
    assert db_session.get(Rider, r2_id).is_online is True

    nearby = find_nearby_eligible_riders(db_session, lat=17.3850, lng=78.4867, radius_km=10.0)
    nearby_ids = {r.id for r, _ in nearby}
    assert r1_id not in nearby_ids
    assert r2_id in nearby_ids
