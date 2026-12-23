import json
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import (  # noqa: E402
    Config,
    Gateway,
    LoginState,
    ensure_clean_account_dir,
    has_session_cookie,
    parse_profile,
    save_session,
)


def make_cfg(**over):
    base = dict(
        account="conta-nova",
        access_token="t" * 40,
        tiksocket_key="chave-de-teste",
        data_dir=Path(tempfile.mkdtemp()),
        ttl_seconds=600,
    )
    base.update(over)
    return Config(**base)


class FakeSupervisor:
    def cancel(self):
        pass


class TestConfig(unittest.TestCase):
    def test_from_env_ok(self):
        cfg = Config.from_env(
            {
                "MANUAL_LOGIN_ACCOUNT": "conta-nova",
                "MANUAL_LOGIN_TOKEN": "t" * 40,
                "TIKSOCKET_KEY": "k",
                "MANUAL_LOGIN_EXPECTED_USERNAME": "@gleicy.cnh",
            }
        )
        self.assertEqual(cfg.expected_username, "gleicy.cnh")
        self.assertEqual(cfg.account_dir, Path("/data/conta-nova"))

    def test_rejects_path_traversal_and_short_token(self):
        with self.assertRaises(ValueError):
            make_cfg(account="../default").validate()
        with self.assertRaises(ValueError):
            make_cfg(access_token="curto").validate()
        with self.assertRaises(ValueError):
            make_cfg(ttl_seconds=99999).validate()


class TestProfileAndCookies(unittest.TestCase):
    def test_parse_profile_tiksocket_format(self):
        body = {
            "data": {
                "user_id_str": "123",
                "username": "gleicy.cnh",
                "screen_name": "Gleicy",
                "avatar_url": "https://example.invalid/a.png",
            }
        }
        self.assertEqual(
            parse_profile(body),
            {
                "id": "123",
                "username": "gleicy.cnh",
                "nickname": "Gleicy",
                "avatar": "https://example.invalid/a.png",
            },
        )
        self.assertIsNone(parse_profile({"data": {}}))
        self.assertIsNone(parse_profile(None))

    def test_session_cookie(self):
        self.assertTrue(has_session_cookie([{"name": "sessionid", "value": "x"}]))
        self.assertTrue(has_session_cookie([{"name": "sessionid_ss", "value": "x"}]))
        self.assertFalse(has_session_cookie([{"name": "sessionid", "value": ""}]))
        self.assertFalse(has_session_cookie([{"name": "outro", "value": "x"}]))


class TestSaveSession(unittest.TestCase):
    def test_saves_encrypted_state_and_profile_atomically(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "conta-nova"
            state = {"cookies": [{"name": "sessionid", "value": "segredo"}]}
            profile = {"id": "1", "username": "nova", "nickname": "", "avatar": ""}
            save_session(folder, state, profile, lambda b: b"ENC:" + b[::-1])
            raw = (folder / "state.bin").read_bytes()
            self.assertNotIn(b"segredo", raw)
            self.assertEqual(json.loads(raw[4:][::-1]), state)
            self.assertEqual(json.loads((folder / "profile.json").read_text()), profile)
            self.assertEqual((folder / "state.bin").stat().st_mode & 0o777, 0o600)

    def test_refuses_overwrite_existing_account(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "default"
            folder.mkdir()
            (folder / "state.bin").write_bytes(b"existente")
            with self.assertRaises(FileExistsError):
                ensure_clean_account_dir(folder)
            with self.assertRaises(FileExistsError):
                save_session(folder, {}, {}, lambda b: b)
            self.assertEqual((folder / "state.bin").read_bytes(), b"existente")


class TestGatewayAuth(unittest.TestCase):
    def test_exclusive_expiring_session(self):
        cfg = make_cfg()
        state = LoginState(status="waiting", deadline=time.time() + 600)
        gw = Gateway(cfg, state, FakeSupervisor())
        self.assertIsNone(gw.authenticate("errado" * 10))
        session = gw.authenticate(cfg.access_token)
        self.assertTrue(session)
        self.assertTrue(gw.authorized(f"manual_login={session}"))
        # Segunda pessoa com o mesmo token não entra: janela exclusiva.
        self.assertIsNone(gw.authenticate(cfg.access_token))
        self.assertFalse(gw.authorized("manual_login=outra"))

    def test_terminal_state_blocks_window(self):
        cfg = make_cfg()
        state = LoginState(status="connected")
        gw = Gateway(cfg, state, FakeSupervisor())
        self.assertIsNone(gw.authenticate(cfg.access_token))
        self.assertFalse(gw.authorized("manual_login=x"))


class TestState(unittest.TestCase):
    def test_terminal_state_does_not_regress(self):
        state = LoginState(status="waiting")
        state.set("connected", profile={"username": "nova"})
        state.set("expired")
        snap = state.snapshot()
        self.assertEqual(snap["status"], "connected")
        self.assertEqual(snap["profile"]["username"], "nova")


if __name__ == "__main__":
    unittest.main()
