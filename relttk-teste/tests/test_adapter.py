import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).parent.parent))
from adapter import map_chat, map_message  # noqa: E402


def test_map_message():
    m = map_message({"server_id": "9", "conv_id": "0:1:1:2", "text": "oi",
                     "own": False, "time": 123, "kind": "text"},
                    {"username": "maria", "name": "Maria"})
    assert m["id"] == "9" and m["from_me"] is False
    assert m["author"] == "maria" and m["at"] == 123


def test_map_chat():
    c = map_chat({"conv_id": "0:1:1:2", "name": "Maria",
                  "username": "@maria", "unread": 1})
    assert c["id"] == "0:1:1:2" and c["username"] == "maria"
    assert c["unread"] is True


def test_qr_link_from_log_last_wins():
    from adapter import qr_link_from_log
    text = ("open this link on your phone: https://vm.tiktok.com/old/\n"
            "waiting for scan...\n"
            "or open this link on your phone: https://vm.tiktok.com/new/\n")
    assert qr_link_from_log(text) == "https://vm.tiktok.com/new/"
    assert qr_link_from_log("sem qr") is None
