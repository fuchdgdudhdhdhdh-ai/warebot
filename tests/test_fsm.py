from datetime import timedelta

from bot import handlers
from bot.handlers import Form
from bot.repo import utcnow

from .conftest import make_cb, make_msg


async def test_full_flow(svc, state):
    await handlers.cmd_start(make_msg("/start"), state, svc)
    assert await state.get_state() == Form.phone.state

    # плохой номер — остаёмся в phone
    m = make_msg("0123456789")
    await handlers.got_phone(m, state, svc)
    assert await state.get_state() == Form.phone.state
    assert ("pair", 1, "0123456789") not in svc.wa.calls

    # хороший номер → код выдан
    m = make_msg("+48 600 100 200")
    await handlers.got_phone(m, state, svc)
    assert await state.get_state() == Form.waiting_link.state
    assert "ABCD-1234" in m.answer.call_args.args[0]
    assert ("pair", 1, "48600100200") in svc.wa.calls

    # сайдкар сообщил о привязке → просим имя
    await handlers.on_paired(svc, 1, "48600100200:1@s.whatsapp.net", "48600100200")
    assert await state.get_state() == Form.name.state
    assert (await svc.repo.get_user(1))["jid"].startswith("48600100200")
    assert await svc.repo.get_pair_request(1) is None

    # слишком короткое имя
    m = make_msg("a")
    await handlers.got_name(m, state, svc)
    assert await state.get_state() == Form.name.state

    # нормальное имя
    m = make_msg("Мария")
    await handlers.got_name(m, state, svc)
    assert await state.get_state() is None
    assert ("set_name", 1, "Мария") in svc.wa.calls
    assert (await svc.repo.get_user(1))["push_name"] == "Мария"
    assert "Готово" in m.answer.call_args.args[0]


async def test_skip_name_uses_default(svc, state):
    await svc.repo.upsert_user(1, "48600100200", "jid")
    await state.set_state(Form.name)
    cb = make_cb("skip_name")
    await handlers.cb_skip_name(cb, state, svc)
    assert ("set_name", 1, "User") in svc.wa.calls
    assert (await svc.repo.get_user(1))["push_name"] == "User"


async def test_name_failure_still_saves(svc, state):
    svc.wa.name_error = True
    await svc.repo.upsert_user(1, "48600100200", "jid")
    await state.set_state(Form.name)
    m = make_msg("Мария")
    await handlers.got_name(m, state, svc)
    assert (await svc.repo.get_user(1))["push_name"] == "Мария"
    assert "не удалось" in m.answer.call_args.args[0]


async def test_second_session_blocked(svc, state):
    await handlers.got_phone(make_msg("48600100200"), state, svc)
    m = make_msg("48600100200")
    await handlers.got_phone(m, state, svc)
    assert m.answer.call_args.args[0] == handlers.BUSY
    assert svc.wa.calls.count(("pair", 1, "48600100200")) == 1


async def test_resend_cooldown_and_after(svc, state):
    await handlers.got_phone(make_msg("48600100200"), state, svc)
    cb = make_cb("resend")
    await handlers.cb_resend(cb, state, svc)
    assert cb.answer.call_args.kwargs.get("show_alert") is True  # раньше 60 с
    assert ("logout", 1) not in svc.wa.calls

    svc.repo.pairs[1]["issued_at"] = utcnow() - timedelta(seconds=61)
    cb = make_cb("resend")
    await handlers.cb_resend(cb, state, svc)
    assert ("logout", 1) in svc.wa.calls
    assert svc.wa.calls.count(("pair", 1, "48600100200")) == 2
    assert svc.repo.pairs[1]["attempts"] == 2


async def test_pair_error_message(svc, state):
    svc.wa.pair_error = "pair_failed"
    m = make_msg("48600100200")
    await handlers.got_phone(m, state, svc)
    assert "Не удалось" in m.answer.call_args.args[0]
    assert await svc.repo.get_pair_request(1) is None


async def test_expired_event_resets(svc, state):
    await handlers.got_phone(make_msg("48600100200"), state, svc)
    await handlers.on_status(svc, 1, "expired")
    assert await svc.repo.get_pair_request(1) is None
    assert await state.get_state() is None
    assert svc.bot.send_message.call_args.args[1] == handlers.EXPIRED


async def test_logout_removes_everything(svc, state):
    await svc.repo.upsert_user(1, "48600100200", "jid")
    m = make_msg("/logout")
    await handlers.cmd_logout(m, state, svc)
    assert await svc.repo.get_user(1) is None
    assert ("logout", 1) in svc.wa.calls


async def test_logged_out_event_deletes_user(svc):
    await svc.repo.upsert_user(1, "48600100200", "jid")
    await handlers.on_status(svc, 1, "logged_out")
    assert await svc.repo.get_user(1) is None
