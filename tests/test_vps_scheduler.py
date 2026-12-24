import io
import json
from datetime import datetime
from unittest.mock import Mock, patch
from zipfile import ZipFile

import pytest

from deploy.scheduler.dispatch import ZONE, delivery, plan, run


def morning(hour, minute, day=24):
    return datetime(2026, 12, day, hour, minute, tzinfo=ZONE)


@pytest.mark.parametrize("hour,minute,action", [(7,29,None), (7,30,"prepare"), (7,55,"increment"),
                                                (8,0,"daily"), (8,15,"check"), (9,0,None)])
def test_schedule(hour, minute, action):
    assert plan(morning(hour, minute)) == action
    assert plan(morning(hour, minute, 26)) is None


@pytest.mark.parametrize("hour,minute,preparing", [(7,30,True),(7,55,True),(8,0,False),(8,15,False)])
def test_dispatch_once(tmp_path, hour, minute, preparing):
    session = Mock()
    session.post.return_value.status_code = 204
    with patch("deploy.scheduler.dispatch.get", return_value={"workflow_runs":[]}), \
         patch("deploy.scheduler.dispatch.delivery", return_value="absent"):
        for _ in range(2):
            run(session, morning(hour, minute), tmp_path)
    session.post.assert_called_once()
    assert session.post.call_args.kwargs["json"] == {"ref":"master", "inputs":{
        "prepare":preparing, "as_daily":not preparing, "dry_run":preparing, "dispatch_day":"2026-12-24"}}


@pytest.mark.parametrize("status", ["sent", "attempted", "uncertain", "unknown"])
def test_check_never_resends_recorded_attempt(tmp_path, status):
    session = Mock()
    with patch("deploy.scheduler.dispatch.get", return_value={"workflow_runs":[]}), \
         patch("deploy.scheduler.dispatch.delivery", return_value=status):
        run(session, morning(8,15), tmp_path)
    session.post.assert_not_called()


@pytest.mark.parametrize("status", ["queued", "in_progress", "completed"])
def test_no_retry_after_active_or_failed_run(tmp_path, status):
    session = Mock()
    runs = [{"status":status, "created_at":"2026-12-24T00:00:30Z","conclusion":"failure"}]
    with patch("deploy.scheduler.dispatch.get", return_value={"workflow_runs":runs}), \
         patch("deploy.scheduler.dispatch.delivery", return_value="absent"):
        run(session, morning(8,15), tmp_path)
    session.post.assert_not_called()


def test_state_readback_from_matching_archive():
    session = Mock()
    archive = io.BytesIO()
    with ZipFile(archive,"w") as z:
        z.writestr("briefings/2026-12-24.json",json.dumps({"status":"sent"}))
    session.get.return_value.content = archive.getvalue()
    artifacts = [{"workflow_run":{"id":1,"head_branch":"master"},"id":4,"created_at":"2026","expired":False}]
    with patch("deploy.scheduler.dispatch.get", side_effect=[
        {"id":3,"state":"active"}, {"artifacts":artifacts}, {"workflow_id":3}]):
        assert delivery(session,"2026-12-24") == "sent"
