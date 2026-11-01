from pathlib import Path

from cdg_common.adapters import Attachment, EmailMessage


def _msg(subject="Hello", ts="2026-10-25T09:00:00", att=None):
    return EmailMessage("", "a@x.com", [], subject, "body text", ts, att or [])


def test_fetch_new_returns_only_unprocessed_and_roundtrips_attachments(ctx):
    ctx.mailbox.deliver(_msg("one", att=[Attachment("c.pdf", "application/pdf", b"%PDF-1.4 abc")]))
    ctx.mailbox.deliver(_msg("two", "2026-10-26T09:00:00"))
    first = ctx.mailbox.fetch_new()
    assert [m.subject for m in first] == ["one", "two"]
    att = first[0].attachments[0]
    assert (att.filename, att.content_type, att.data) == ("c.pdf", "application/pdf", b"%PDF-1.4 abc")
    assert first[0].to_addrs == ["driver.relations@cdg-sim.example"] and first[0].body.strip() == "body text"
    ctx.mailbox.mark_processed([first[0].message_id])
    assert [m.subject for m in ctx.mailbox.fetch_new()] == ["two"]
    ctx.mailbox.mark_processed([first[1].message_id])
    assert ctx.mailbox.fetch_new() == []


def test_since_watermark_filters_by_received_time(ctx):
    ctx.mailbox.deliver(_msg("early", "2026-10-25T08:00:00"))
    ctx.mailbox.deliver(_msg("late", "2026-10-25T18:00:00"))
    assert [m.subject for m in ctx.mailbox.fetch_new(since="2026-10-25T12:00:00")] == ["late"]


def test_send_goes_to_outbox_not_inbox_and_every_message_is_an_eml_file(ctx):
    mid = ctx.mailbox.send(_msg("reminder"))
    assert ctx.mailbox.fetch_new() == []
    out = ctx.mailbox.outbox()
    assert [m.subject for m in out] == ["reminder"] and out[0].direction == "out" and out[0].message_id == mid
    eml = list((Path(ctx.root) / "sim" / "mailbox" / "eml").glob("*.eml"))
    assert len(eml) == 1 and b"Subject: reminder" in eml[0].read_bytes()


def test_message_ids_are_unique_and_duplicates_ignored(ctx):
    a, b = ctx.mailbox.send(_msg("a")), ctx.mailbox.send(_msg("b"))
    assert a != b and ctx.mailbox.count("out") == 2
