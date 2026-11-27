"""Command line for Forge Browser: ``python3 -m forge.browser ...``

    search "query" [--max 5] [--json]        keyless web search
    fetch URL [--offset N] [--max-chars N]   page -> clean Markdown
    fetch-any URL [--json]                   any file type -> text/result
    render URL [--json]                      page after JavaScript (CDP engine)
    snapshot URL                             accessibility tree + elements
    screenshot URL --out shot.png            PNG of the rendered page
    describe FILE                            vision-seat description of an image
    transcribe FILE                          local transcription of audio
    research "topic" [--queries "a,b"]       prints the plan (the gate)
    research "topic" --yes [--out report.md] runs the approved plan
    verify page.html --workspace DIR         #65-style project page check
    engines                                  what this machine has
    vault create|list                        the encrypted login vault
    vault add SITE                           prompts for user + password
    vault remove SITE
    history export <file>                    the visit history out as JSON
    reports                                  list the saved research reports
    doorway [--port N] [--host H]            the local doorway for other programs (Fyrn)
    window-read URL [--json] [--max-chars N] read a page in the real browser window
    --version                                what changed in this version

Human-readable output by default; --json prints the exact dicts the
library returns. Vault passwords are prompted with no echo and are
never accepted as command-line arguments. Errors print one plain
line to stderr and exit 2.
"""

import argparse
import getpass
import json
import os
import sys
import time

from .errors import BrowserError
from .fetch import fetch
from .search import search


def _print_json(data):
    print(json.dumps(data, indent=2))


def _cmd_search(args):
    results = search(args.query, max_results=args.max)
    if args.json:
        _print_json([r.to_dict() for r in results])
    elif not results:
        print("No results.")
    else:
        for index, result in enumerate(results, 1):
            print(f"{index}. {result.title}")
            print(f"   {result.url}")
            if result.snippet:
                print(f"   {result.snippet}")
    return 0


def _cmd_fetch(args):
    page = fetch(args.url, max_chars=args.max_chars, offset=args.offset,
                 allow_local=args.allow_local)
    if args.json:
        _print_json(page.to_dict())
        return 0
    print(f"# {page.title or page.final_url}")
    print(f"Source: {page.final_url}")
    print()
    print(page.markdown)
    if page.truncated:
        print()
        print(f"[... {page.total_chars - (page.offset + len(page.markdown))} more chars — "
              f"fetch again with --offset {page.next_offset}]")
    return 0


def _cmd_fetch_any(args):
    from .files import fetch_any
    result = fetch_any(args.url, allow_local=args.allow_local)
    if args.json:
        _print_json(result.to_dict())
        return 0
    print(f"{result.kind}: {result.final_url} ({result.size_bytes} bytes)")
    if result.saved_path:
        print(f"Saved: {result.saved_path}")
    for note in result.notes:
        print(f"Note: {note}")
    if result.text:
        print()
        print(result.text)
    return 0


def _cmd_render(args):
    from .render import render
    page = render(args.url, engine=args.engine, max_chars=args.max_chars,
                  offset=args.offset, allow_local=args.allow_local)
    if args.json:
        _print_json(page.to_dict())
        return 0
    print(f"# {page.title or page.final_url}")
    print(f"Source: {page.final_url} (rendered)")
    print()
    print(page.markdown)
    if page.truncated:
        print(f"\n[... more — render again with --offset {page.next_offset}]")
    return 0


def _redact_snapshot_elements(data):
    """Snapshot data with password/hidden input values blanked
    (G-S5): the engine reports every input's value, including
    passwords, and the terminal must never print them. Returns a
    copy; the library result is untouched."""
    elements = []
    for element in data.get("elements", []):
        if (element.get("tag") == "input"
                and str(element.get("type", "")).lower()
                in ("password", "hidden")):
            element = dict(element, text="")
        elements.append(element)
    return dict(data, elements=elements)


def _cmd_snapshot(args):
    from .render import snapshot
    data = _redact_snapshot_elements(
        snapshot(args.url, engine=args.engine,
                 allow_local=args.allow_local))
    if args.json:
        _print_json(data)
        return 0
    print(f"# {data['title'] or data['url']}  (engine: {data['engine']})")
    print(data["snapshot"])
    print()
    print("Elements:")
    for element in data["elements"]:
        print(f"[{element['i']}] {element['tag']} {element['text']}".rstrip())
    return 0


def _cmd_screenshot(args):
    from .render import screenshot
    path = screenshot(args.url, args.out, engine=args.engine,
                      allow_local=args.allow_local)
    print(f"Screenshot saved: {path}")
    return 0


def _cmd_describe(args):
    # T4: image describing is an AI feature — the master switch
    # kills it (the chat toggle does not; describe is not chat).
    from .media import describe_saved_image, pick_vision_model
    from .seats import load_seats
    if not load_seats()["ai_enabled"]:
        print("AI is off — turn it back on in the browser's chat dock "
              "(or delete ~/.forge/seats.json).")
        return 0
    if not pick_vision_model():
        raise BrowserError(
            "no local vision seat is configured — Ollama is not answering "
            "or no vision model is installed (see BROWSER.md: vision seat)")
    text = describe_saved_image(args.file)
    if not text:
        raise BrowserError("the vision seat returned no description")
    print(text)
    return 0


def _cmd_transcribe(args):
    from .media import transcribe_saved_audio_detailed
    text, reason = transcribe_saved_audio_detailed(args.file)
    if text:
        print(text)
        return 0
    if reason == "no-transcriber":
        raise BrowserError(
            "no local transcription backend is installed — install whisper "
            "or set FORGE_TRANSCRIBE_CMD (see BROWSER.md)")
    if reason == "no-speech":
        raise BrowserError("the transcriber heard no speech in that file")
    raise BrowserError("transcription failed — the backend errored")


def _cmd_research(args):
    from .research import format_plan, make_plan, run_research
    queries = [q.strip() for q in (args.queries or "").split(",") if q.strip()] or None
    plan = make_plan(args.topic, queries=queries, max_pages=args.max_pages)
    if not args.yes:
        print(format_plan(plan))
        print()
        print("Plan only — nothing was searched. Run again with --yes to approve and run it.")
        return 0
    report, _sources = run_research(plan, approved=True)
    if args.out:
        try:
            with open(args.out, "w", encoding="utf-8") as handle:
                handle.write(report)
        except OSError as exc:
            # G-C25: a file error is a plain BrowserError, not a
            # traceback — main() only catches BrowserError.
            raise BrowserError(
                f"could not write the report to {args.out} ({exc})") from exc
        print(f"Report written: {args.out}")
    else:
        print(report)
    return 0


def _cmd_verify(args):
    from .verify import verify_in_browser
    result = verify_in_browser(args.target, args.workspace,
                               engine=args.engine)
    if args.json:
        _print_json(result)
        return 0
    print(f"Verified: {result['target']} (rendered: {result['rendered']})")
    if result.get("screenshot"):
        print(f"Screenshot: {result['screenshot']}")
    if result.get("note"):
        print(f"Note: {result['note']}")
    print()
    print(result["text"])
    return 0


def _cmd_engines(args):
    from .engines import engine_status, format_status
    status = engine_status()
    if args.json:
        _print_json(status)
    else:
        print(format_status(status))
    return 0


def _vault_passphrase(confirm=False):
    phrase = os.environ.get("FORGE_BROWSER_VAULT_PASSPHRASE", "")
    if phrase:
        return phrase
    phrase = getpass.getpass("Vault passphrase: ")
    if confirm:
        again = getpass.getpass("Repeat passphrase: ")
        if phrase != again:
            raise BrowserError("the passphrases did not match")
    return phrase


def _cmd_vault(args):
    from .vault import Vault, default_vault_path
    path = default_vault_path()
    if args.action == "create":
        Vault.create(path, _vault_passphrase(confirm=True))
        print(f"Vault created: {path}")
        return 0
    vault = Vault.open(path, _vault_passphrase())
    if args.action == "list":
        entries = vault.list_entries()
        if not entries:
            print("The vault is empty.")
        for entry in entries:
            print(f"{entry['site']} — user: {entry['username']}"
                  + (f" ({entry['notes']})" if entry["notes"] else ""))
        return 0
    if args.action == "add":
        username = input(f"Username for {args.site}: ").strip()
        password = getpass.getpass("Password (not shown): ")
        notes = input("Notes (optional): ").strip()
        vault.set(args.site, username, password, notes)
        print(f"Saved: {args.site}")
        return 0
    if args.action == "remove":
        print("Removed." if vault.delete(args.site) else "No such entry.")
        return 0
    raise BrowserError(f"unknown vault action {args.action}")


def _cmd_chat(args):
    from .chat import ChatSession, LiveDisplay, format_duration, step_words
    from .seats import load_seats
    seats = load_seats()
    if not seats["ai_enabled"] or not seats["features"]["chat"]:
        print("AI is off — turn it back on in the browser's chat dock "
              "(or delete ~/.forge/seats.json).")
        return 0
    session = ChatSession()
    print(f"Forge Browser chat — brain: {session.model or 'none'} "
          "(type quit to leave)")
    while True:
        try:
            text = input("you> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return 0
        if text.lower() in ("quit", "exit"):
            return 0
        if not text:
            continue
        display = LiveDisplay()
        turn_started = time.monotonic()
        shown_any = {"value": False}
        # V2: seconds spent at the plan prompt this turn — never
        # counted as work on the "(took …)" line.
        waited = {"seconds": 0.0}

        def on_chunk(delta):
            shown = display.feed(delta)
            if shown:
                shown_any["value"] = True
                print(shown, end="", flush=True)

        def ask_plan(plan_text, kind):
            print(f"\nPlan: {plan_text}")
            wait_started = time.monotonic()
            try:
                try:
                    reply = input("Allow it? [y/N] ").strip().lower()
                except (EOFError, KeyboardInterrupt):
                    return False
                if reply not in ("y", "yes"):
                    return False
                # P5: after a yes, a cheap kind can be always-allowed
                # so the same step stops asking every turn.
                from .seats import ALWAYS_ALLOWABLE_KINDS, set_always_allow
                if kind in ALWAYS_ALLOWABLE_KINDS:
                    try:
                        always = input(
                            f"Always allow {kind} from now on? [y/N] "
                            ).strip().lower()
                    except (EOFError, KeyboardInterrupt):
                        return True
                    if always in ("y", "yes"):
                        set_always_allow(kind, True)
                return True
            finally:
                waited["seconds"] += time.monotonic() - wait_started

        def on_progress(text):
            print(f"  [research] {text}", flush=True)

        def on_research_done(report, sources, error=None):
            if error:
                print(f"\n[research failed] {error}")
            else:
                print(f"\n[research done]\n{report}")

        def on_action(kind, action):
            # V1/V4: plain words, no turn-relative time — the old
            # "(12s)" read as the action's duration when it was
            # the turn's age. The duration lands when the step
            # finishes, below.
            print(f"  … {step_words(kind)}", flush=True)

        def on_step_done(kind, seconds):
            # V4: the step log — each finished step notes how
            # long it took.
            print(f"  … {step_words(kind)} took "
                  f"{format_duration(seconds)}", flush=True)

        try:
            _answer, opens = session.ask(
                text, on_action=on_action,
                on_chunk=on_chunk, on_plan=ask_plan,
                on_step_done=on_step_done,
                on_note=lambda text: print(f"  ({text})", flush=True),
                on_progress=on_progress, on_research_done=on_research_done)
        except Exception as exc:
            # H4: a cut-off stream keeps its last words and is
            # marked cut off, so a partial answer never reads
            # as finished.
            rest = display.flush()
            if rest:
                print(rest, end="", flush=True)
            if shown_any["value"]:
                print(" …(cut off)")
            print(f"forge browser: {exc}")
            continue
        # The answer already streamed above, line by line; only
        # the held remainder is left to print.
        rest = display.flush()
        if rest:
            print(rest, end="", flush=True)
        took = time.monotonic() - turn_started - waited["seconds"]
        # V2/V5: working time only (the plan-prompt wait is named,
        # not counted), "<1s" under a second.
        parts = [f"took {format_duration(took)}"]
        if session.last_speed:
            parts.append(f"{session.last_speed:.1f} tok/s")
        if waited["seconds"] >= 1:
            parts.append(f"{int(waited['seconds'])}s waiting")
        print("\n(" + ", ".join(parts) + ")")
        # I10: what retrieval did this turn, in plain words.
        from .retrieve import retrieve_note
        note = retrieve_note(getattr(session, "_retrieve_last", None))
        if note:
            print(note)
        for url in opens:
            print(f"  (open in a tab in the window: {url})")


def _cmd_cards(args):
    from .cards import list_cards
    cards = list_cards()
    if not cards:
        print("no cards — built-ins live in forge/browser/cards/, "
              "yours in ~/.forge/browser-cards/")
        return 0
    for card in cards:
        # O1: a broken card shows its break, not a silent absence.
        if card.error:
            print(f"{card.name:24} BROKEN: {card.error}")
        else:
            print(f"{card.name:24} {card.title}")
    return 0


def _cmd_card(args):
    from .cards import new_card, run_card, validate_card
    # G-C26: check/new are flags now (card --check <name>,
    # card --new <name>), so cards named "check" or "new" can be
    # run. `card check <name>` / `card new <name>` still work as
    # before when a name follows; with no name after them, a card
    # actually named check or new runs.
    if getattr(args, "check", False):
        ok, message = validate_card(args.name)
        print(message)
        return 0 if ok else 1
    if getattr(args, "new", False):
        try:
            path = new_card(args.name)
        except Exception as exc:
            print(f"forge browser: {exc}")
            return 1
        print(f"New card: {path}")
        return 0
    # O10: `card check <name>` validates without running;
    # `card new <name>` scaffolds a new card file.
    if args.name == "check" and args.question:
        ok, message = validate_card(args.question or "")
        print(message)
        return 0 if ok else 1
    if args.name == "new" and args.question:
        try:
            path = new_card(args.question or "")
        except Exception as exc:
            print(f"forge browser: {exc}")
            return 1
        print(f"New card: {path}")
        return 0
    from .chat import ChatSession, LiveDisplay
    session = ChatSession()
    display = LiveDisplay()
    shown_any = {"value": False}

    def on_chunk(delta):
        shown = display.feed(delta)
        if shown:
            shown_any["value"] = True
            print(shown, end="", flush=True)

    try:
        _answer, opens = run_card(
            session, args.name, question=args.question or "",
            on_action=lambda kind, a: print(f"  … {kind}"),
            on_chunk=on_chunk,
            on_progress=lambda text: print(f"  [{text}]", flush=True))
    except Exception as exc:
        # H4: a cut-off stream keeps its last words and is
        # marked cut off, so a partial answer never reads
        # as finished.
        rest = display.flush()
        if rest:
            print(rest, end="", flush=True)
        if shown_any["value"]:
            print(" …(cut off)")
        print(f"forge browser: {exc}")
        return 1
    rest = display.flush()
    if rest:
        print(rest, end="", flush=True)
    print()
    # O9: pages the card opened are named, like chat's open does.
    for url in opens:
        print(f"  (open in a tab in the window: {url})")
    return 0


def _cmd_memory(args):
    from .memory import export_memory, forget, list_entries, remember, search_entries
    if args.action == "add":
        if not args.value:
            print("usage: memory add <what to remember>")
            return 1
        entry = remember(args.value, source="cli")
        if entry is None:
            # G-C24: remember() returns None for blank text — the
            # old code read entry['text'] and crashed with
            # TypeError on whitespace-only input.
            print("nothing to remember, that was blank")
            return 1
        print(f"remembered: {entry['text']}")
        return 0
    if args.action == "forget":
        removed = forget(args.value)
        print(f"forgot {removed} entr{'y' if removed == 1 else 'ies'}"
              if removed else "nothing matched that")
        return 0
    if args.action == "export":
        path = export_memory(
            args.value or os.path.expanduser("~/.forge/memory-export.json"))
        print(f"exported {len(list_entries())} entries to {path}")
        return 0
    if args.action == "search":
        from .memory import EmbedCache
        from .retrieve import embed_texts
        found = search_entries(args.value, top_k=5, embed_fn=embed_texts,
                               embed_cache=EmbedCache())
        for entry in found:
            print(f"- {entry['text']}")
        if not found:
            print("nothing relevant remembered")
        return 0
    if args.action == "sites":
        from .memory import list_site_memory
        sites = list_site_memory()
        if not sites["blocked"] and not sites["allowed"]:
            print("no per-site memory rules — the sensitive-page list decides")
            return 0
        for host in sites["blocked"]:
            print(f"blocked: {host} (no memory there)")
        for host in sites["allowed"]:
            print(f"allowed: {host} (memory stays on there)")
        return 0
    if args.action in ("site-block", "site-allow", "site-clear"):
        from .memory import (allow_site_memory, block_site_memory,
                             clear_site_memory)
        if not args.value:
            print(f"usage: memory {args.action} <site>")
            return 1
        if args.action == "site-block":
            host = block_site_memory(args.value)
            print(f"memory off on {host} (and its subdomains)" if host
                  else "could not read a site from that")
        elif args.action == "site-allow":
            host = allow_site_memory(args.value)
            print(f"memory stays on for {host} (and its subdomains)" if host
                  else "could not read a site from that")
        else:
            host = clear_site_memory(args.value)
            print(f"no per-site rule for {host} any more" if host
                  else "could not read a site from that")
        return 0
    if args.action == "page-forget":
        from .memory import forget_page
        if not args.value:
            print("usage: memory page-forget <url or title>")
            return 1
        removed = forget_page(args.value)
        print(f"forgot {removed} stored page{'s' if removed != 1 else ''}"
              if removed else "no stored page matched that")
        return 0
    if args.action == "pages":
        from .memory import list_pages, search_pages
        if args.value:
            from .memory import EmbedCache
            from .retrieve import embed_texts
            found = search_pages(args.value, embed_fn=embed_texts,
                                 embed_cache=EmbedCache())
            for entry in found:
                print(f"{entry['title']} — {entry['url']}\n  {entry['text'][:200]}")
            if not found:
                print("nothing in your visited pages matches that")
        else:
            # G-C35: the page list is loaded once — the old code
            # re-read and re-parsed the file for the empty check.
            pages = list_pages()
            for page in pages:
                print(f"{page['title']} — {page['url']} ({page['chunks']} chunks)")
            if not pages:
                print("no pages remembered yet")
        return 0
    entries = list_entries()
    if not entries:
        print("nothing remembered yet — say 'remember ...' in chat, "
              "or: memory add <text>")
        return 0
    for entry in entries:
        print(f"{entry['id']}  {entry['text']}")
    return 0


def _cmd_voice(args):
    import time
    from .seats import seats_enabled
    # T3: the CLI voice path honors the same chat gate as the
    # dock mic — AI/chat off means no recording.
    if not seats_enabled("chat"):
        print("AI is off — turn it back on in the browser's chat dock "
              "(or delete ~/.forge/seats.json).")
        return 0
    from .voice import (MAX_RECORD_SECONDS, Recorder, find_recorder,
                        transcribe_recording_detailed)
    if find_recorder() is None:
        print("no microphone recorder found (arecord, parecord, or ffmpeg)")
        return 1
    recorder = Recorder()
    if not recorder.start():
        print("couldn't start the microphone")
        return 1
    # G-C23: negative seconds used to reach time.sleep(-5) and
    # crash with ValueError — clamp to 0 first.
    seconds = max(0, min(args.seconds, MAX_RECORD_SECONDS))
    print(f"recording for {seconds}s — speak now…")
    time.sleep(seconds)
    path = recorder.stop()
    if path is None:
        print("nothing recorded — check the microphone")
        return 1
    text, reason = transcribe_recording_detailed(path)
    try:
        os.unlink(path)
    except OSError:
        pass
    if text:
        print(text)
        return 0
    if reason == "no-transcriber":
        print("no transcriber is installed — install whisper or set "
              "FORGE_TRANSCRIBE_CMD (see BROWSER.md)")
    elif reason == "failed":
        print("transcription failed — the backend errored")
    else:
        print("couldn't make out anything in the recording")
    return 0


def _cmd_brief(args):
    # T2: the brief is a brain job — it does not build when
    # AI/chat is off.
    from .seats import seats_enabled
    if not seats_enabled("chat"):
        print("AI is off — turn it back on in the browser's chat dock "
              "(or delete ~/.forge/seats.json).")
        return 0
    from .brief import brief_text, build_brief, build_today_brief
    from .chat import ChatSession
    session = ChatSession()
    if getattr(args, "when", None) == "today":
        # U6: today's brief so far — a full build, not cached.
        print(brief_text(build_today_brief(
            session if session.model else None), when="today"))
    else:
        print(brief_text(build_brief(session if session.model else None)))
    return 0


def _cmd_preview(args):
    from .preview import preview_url
    text = preview_url(args.url)
    print(text or "nothing to preview for that link")
    return 0


def _cmd_history(args):
    # I4: the visit history out to a file — the smallest real
    # export, mirroring `memory export`.
    from .titles import load_history
    if args.action == "export":
        entries = load_history()
        path = args.value or os.path.expanduser(
            "~/.forge/history-export.json")
        try:
            with open(path, "w", encoding="utf-8") as handle:
                json.dump({"visits": entries}, handle, indent=2)
        except OSError as exc:
            # G-C25: a file error is a plain BrowserError, not a
            # traceback — main() only catches BrowserError.
            raise BrowserError(
                f"could not write the history export to {path} "
                f"({exc})") from exc
        print(f"exported {len(entries)} visits to {path}")
        return 0
    print("usage: history export <file>")
    return 1


def _cmd_reports(args):
    # I4: the saved research reports, newest first.
    from .research import list_reports
    reports = list_reports()
    if not reports:
        print("no saved research reports yet — run a research plan "
              "with --yes and the report is saved here")
        return 0
    for report in reports:
        when = (time.strftime("%Y-%m-%d", time.localtime(report["at"]))
                if report["at"] else "?")
        print(f"{when}  {report['topic']}  ({report['name']})")
    return 0


def _cmd_app(args):
    from .app import run_app
    return run_app(args.url)


def _cmd_seats(args):
    """The dock picker, from the terminal: `seats` lists the picks
    and toggles; `seats brain qwen3:4b` picks a brain; `seats brain
    auto` clears the pick; `seats ai off` kills all AI features."""
    from .seats import load_seats, set_feature, set_seat
    seats = load_seats()
    if args.what is None:
        for key in ("brain", "fast", "vision"):
            print(f"{key:8} {seats[key] or '(auto)'}")
        print(f"ai: {'on' if seats['ai_enabled'] else 'off'}")
        for name, on in seats["features"].items():
            print(f"{name:8} {'on' if on else 'off'}")
        return 0
    if args.what in ("brain", "fast", "vision"):
        if args.value is None:
            print(f"{args.what}: {seats[args.what] or '(auto)'}")
            return 0
        set_seat(args.what, None if args.value == "auto" else args.value)
        print(f"{args.what}: {args.value}")
        return 0
    if args.what in ("ai", "chat", "tidy_titles", "memory"):
        if args.value not in ("on", "off"):
            print(f"usage: seats {args.what} on|off")
            return 1
        set_feature(args.what, args.value == "on")
        print(f"{args.what}: {args.value}")
        return 0
    print(f"unknown seat or feature: {args.what}")
    return 1


def _cmd_doorway(args):
    from .doorway import run_doorway
    return run_doorway(port=args.port, host=args.host)


# How long window-read waits for a launched window to come up,
# and how long one window job may take before the wait gives up.
_WINDOW_LAUNCH_WAIT_S = 60
_WINDOW_JOB_TIMEOUT_S = 180


def _read_app_jobs():
    """(port, token) from the running window's discovery file
    (~/.forge/app-jobs.json), or None when no window is running
    (or the file is not readable as one)."""
    path = os.path.join(os.path.expanduser("~"), ".forge",
                        "app-jobs.json")
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
        return int(data["port"]), str(data["token"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _app_endpoint_alive(port, timeout=2):
    """True when the app's local page server answers on the
    port: any HTTP answer at all means the server is up."""
    import urllib.error
    import urllib.request
    try:
        with urllib.request.urlopen(
                f"http://127.0.0.1:{port}/", timeout=timeout):
            return True
    except urllib.error.HTTPError:
        return True
    except Exception:
        return False


def _post_window_job(port, token, url, timeout=_WINDOW_JOB_TIMEOUT_S):
    """POST one open job to the running window; returns
    (status, answer). Raises BrowserError, in plain words, when
    the window cannot be reached or its answer is not JSON."""
    import urllib.error
    import urllib.parse
    import urllib.request
    body = json.dumps({"type": "open", "url": url}).encode("utf-8")
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}/window-job"
        f"?token={urllib.parse.quote(token)}",
        data=body, headers={"Content-Type": "application/json"},
        method="POST")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as resp:
            status, raw = resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        status, raw = exc.code, exc.read()
    except (urllib.error.URLError, OSError) as exc:
        raise BrowserError(
            f"the browser window did not answer ({exc})") from exc
    try:
        answer = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise BrowserError(
            "the browser window sent back an answer that was "
            "not JSON") from None
    if not isinstance(answer, dict):
        raise BrowserError(
            "the browser window sent back an answer that was "
            "not a JSON object")
    return status, answer


def _launch_app_detached(url):
    """Start the Forge Browser window on the URL, detached (the
    style Fyrn's open_in_browser uses): its own session, output
    to nowhere, this command does not wait on it."""
    import subprocess
    root = os.path.dirname(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))))
    return subprocess.Popen(
        [sys.executable, "-m", "forge.browser", "app", url],
        cwd=root, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, start_new_session=True)


def _wait_for_window_app(timeout=None):
    """Poll the discovery file until the launched window's page
    server answers; (port, token), or None when the wait runs
    out."""
    if timeout is None:
        timeout = _WINDOW_LAUNCH_WAIT_S
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        found = _read_app_jobs()
        if found is not None and _app_endpoint_alive(found[0]):
            return found
        time.sleep(0.5)
    return None


def _cmd_window_read(args):
    """Read one page in the real Forge Browser window: the page
    opens in an agent tab the person can watch, and the
    markdown is the window's own read of the rendered page.
    When no window is running, one is launched on the URL
    first. There is no headless fallback: if the window path
    fails, the command fails plainly, the way fetch fails."""
    from ._http import check_fetch_url
    url = (args.url or "").strip()
    if not url.startswith(("http://", "https://")):
        raise BrowserError(
            f"window-read only takes http(s) pages, "
            f"refused {args.url!r}")
    check_fetch_url(url, allow_local=args.allow_local)
    endpoint = _read_app_jobs()
    if endpoint is not None and not _app_endpoint_alive(endpoint[0]):
        endpoint = None  # a stale discovery file: the app is gone
    if endpoint is None:
        _launch_app_detached(url)
        endpoint = _wait_for_window_app()
        if endpoint is None:
            raise BrowserError(
                "the browser window could not be started")
    port, token = endpoint
    status, answer = 0, {}
    for _attempt in range(20):
        status, answer = _post_window_job(port, token, url)
        if status != 503:
            break
        # 503: the window is still starting (its job handler is
        # installed as the window is built). Wait and retry.
        time.sleep(1)
    if status != 200 or answer.get("state") not in ("done", "failed"):
        raise BrowserError(
            answer.get("error")
            or f"the window refused the job (HTTP {status})")
    if answer["state"] == "failed":
        raise BrowserError(answer.get("error") or "the window job failed")
    result = answer["result"]
    markdown = result.get("markdown", "")
    truncated = bool(result.get("truncated"))
    if args.max_chars and len(markdown) > args.max_chars:
        markdown = markdown[:args.max_chars]
        truncated = True
    if args.json:
        _print_json({"url": url,
                     "final_url": result.get("final_url", url),
                     "title": result.get("title", ""),
                     "markdown": markdown,
                     "truncated": truncated,
                     "screenshot_path": result.get("screenshot_path"),
                     "markdown_path": result.get("markdown_path")})
        return 0
    print(f"# {result.get('title') or result.get('final_url') or url}")
    print(f"Source: {result.get('final_url', url)}")
    print()
    print(markdown)
    if truncated:
        print()
        print(f"[cut here: the full text is in "
              f"{result.get('markdown_path')}]")
    return 0


def _cmd_open(args):
    from .cdp import open_browser_window
    result = open_browser_window(args.url)
    if result["started"]:
        print(f"Forge Browser window opened — showing {result['url']}")
    else:
        print(f"Forge Browser window was already open — took it to {result['url']}")
    print(f"Anything can drive this window at {result['endpoint']} "
          "(Code Forge will, later). Close the window when you're done.")
    return 0


def main(argv=None):
    # I3: --version prints the whatsnew line — engine-room parity
    # with the window's "what changed" line. Imported here, not
    # at the top: whatsnew reads the package version, and cli is
    # imported while the package is still loading.
    from . import __version__
    from .whatsnew import whats_new_line
    parser = argparse.ArgumentParser(
        prog="forge.browser",
        description="Forge Browser — a standalone keyless, multimodal AI browser.")
    parser.add_argument("--version", action="version",
                        version=whats_new_line(__version__),
                        help="print what changed in this version")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("chat", help="talk to the browser in the terminal (local model)")
    p.set_defaults(func=_cmd_chat)

    p = sub.add_parser("cards", help="list the saved workflow cards")
    p.set_defaults(func=_cmd_cards)

    p = sub.add_parser("card", help="run one saved workflow card "
                                    "(card --check <name> validates, "
                                    "card --new <name> scaffolds)")
    p.add_argument("name", help="card name, e.g. summarize-page")
    p.add_argument("question", nargs="?", default="",
                   help="the question or topic the card works on")
    p.add_argument("--check", action="store_true",
                   help="validate the card instead of running it")
    p.add_argument("--new", action="store_true",
                   help="scaffold a new card with this name")
    p.set_defaults(func=_cmd_card)

    p = sub.add_parser("memory", help="the remembered facts (list/add/forget/search/export/pages/page-forget/sites)")
    p.add_argument("action", nargs="?", default="list",
                   choices=["list", "add", "forget", "search", "export", "pages",
                            "page-forget",
                            "sites", "site-block", "site-allow", "site-clear"])
    p.add_argument("value", nargs="?", default="",
                   help="the fact, the search, or the export path")
    p.set_defaults(func=_cmd_memory)

    p = sub.add_parser("brief", help="the morning brief — what yesterday's browsing was about")
    p.add_argument("when", nargs="?", default=None, choices=["today"],
                   help="'today' briefs today so far instead of yesterday")
    p.set_defaults(func=_cmd_brief)

    p = sub.add_parser("preview", help="two lines about where a link goes (fetched on demand)")
    p.add_argument("url")
    p.set_defaults(func=_cmd_preview)

    p = sub.add_parser("seats", help="the model seats + AI toggles (same as the dock picker)")
    p.add_argument("what", nargs="?", default=None,
                   choices=["brain", "fast", "vision", "ai", "chat",
                            "tidy_titles", "memory"],
                   help="seat or feature to show/set")
    p.add_argument("value", nargs="?", default=None,
                   help="model name, 'auto', or on|off")
    p.set_defaults(func=_cmd_seats)

    p = sub.add_parser("voice", help="record the microphone and transcribe it (local whisper)")
    p.add_argument("seconds", nargs="?", type=int, default=5,
                   help="how long to record (default 5)")
    p.set_defaults(func=_cmd_voice)

    p = sub.add_parser("app", help="Forge Browser the program — its own browser window")
    p.add_argument("url", nargs="?", default=None, help="page to start on")
    p.set_defaults(func=_cmd_app)

    p = sub.add_parser("open", help="open the browser itself — a real window on your desktop")
    p.add_argument("url", nargs="?", default="https://lite.duckduckgo.com/lite/",
                   help="page to open on (default: the keyless search page)")
    p.set_defaults(func=_cmd_open)

    p = sub.add_parser("search", help="search the web (no API key)")
    p.add_argument("query")
    p.add_argument("--max", type=int, default=5)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=_cmd_search)

    p = sub.add_parser("fetch", help="fetch one page as clean Markdown")
    p.add_argument("url")
    p.add_argument("--offset", type=int, default=0)
    p.add_argument("--max-chars", type=int, default=12000)
    p.add_argument("--json", action="store_true")
    p.add_argument("--allow-local", action="store_true",
                   help="also fetch 127.0.0.1 / LAN addresses")
    p.set_defaults(func=_cmd_fetch)

    p = sub.add_parser("fetch-any", help="fetch any file type (PDF, image, audio, data...)")
    p.add_argument("url")
    p.add_argument("--json", action="store_true")
    p.add_argument("--allow-local", action="store_true",
                   help="also fetch 127.0.0.1 / LAN addresses")
    p.set_defaults(func=_cmd_fetch_any)

    p = sub.add_parser("render", help="fetch the page after JavaScript, via a local engine")
    p.add_argument("url")
    p.add_argument("--engine", choices=["auto", "chromium", "lightpanda",
                                        "kitesurf"], default="auto",
                   help="which local engine renders the page")
    p.add_argument("--offset", type=int, default=0)
    p.add_argument("--max-chars", type=int, default=12000)
    p.add_argument("--json", action="store_true")
    p.add_argument("--allow-local", action="store_true",
                   help="also fetch 127.0.0.1 / LAN addresses")
    p.set_defaults(func=_cmd_render)

    p = sub.add_parser("snapshot", help="accessibility snapshot + numbered elements")
    p.add_argument("url")
    p.add_argument("--engine", choices=["auto", "chromium", "lightpanda",
                                        "kitesurf"], default="auto",
                   help="which local engine renders the page")
    p.add_argument("--json", action="store_true")
    p.add_argument("--allow-local", action="store_true",
                   help="also fetch 127.0.0.1 / LAN addresses")
    p.set_defaults(func=_cmd_snapshot)

    p = sub.add_parser("screenshot", help="save a PNG screenshot of a rendered page")
    p.add_argument("url")
    p.add_argument("--out", required=True)
    p.add_argument("--engine", choices=["auto", "chromium", "lightpanda",
                                        "kitesurf"], default="auto",
                   help="which local engine renders the page")
    p.add_argument("--allow-local", action="store_true",
                   help="also fetch 127.0.0.1 / LAN addresses")
    p.set_defaults(func=_cmd_screenshot)

    p = sub.add_parser("describe", help="describe an image with the local vision seat")
    p.add_argument("file")
    p.set_defaults(func=_cmd_describe)

    p = sub.add_parser("transcribe", help="transcribe audio with a local backend")
    p.add_argument("file")
    p.set_defaults(func=_cmd_transcribe)

    p = sub.add_parser("research", help="plan-gated research with a cited report")
    p.add_argument("topic")
    p.add_argument("--queries", default="", help="comma-separated searches (default: the topic)")
    p.add_argument("--max-pages", type=int, default=6)
    p.add_argument("--yes", action="store_true", help="approve the plan and run it")
    p.add_argument("--out", default="", help="write the report to this file")
    p.set_defaults(func=_cmd_research)

    p = sub.add_parser("verify", help="check a project page the #65 way")
    p.add_argument("target")
    p.add_argument("--workspace", required=True)
    p.add_argument("--engine", choices=["auto", "chromium", "lightpanda",
                                        "kitesurf"], default="auto",
                   help="which local engine renders the page")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=_cmd_verify)

    p = sub.add_parser("engines", help="what browser power this machine has")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=_cmd_engines)

    p = sub.add_parser("vault", help="the encrypted login vault")
    p.add_argument("action", choices=["create", "list", "add", "remove"])
    p.add_argument("site", nargs="?", default="")
    p.set_defaults(func=_cmd_vault)

    p = sub.add_parser("history", help="the visit history "
                                       "(history export <file> saves it as JSON)")
    p.add_argument("action", nargs="?", default=None,
                   choices=["export"])
    p.add_argument("value", nargs="?", default="",
                   help="the export path "
                        "(default: ~/.forge/history-export.json)")
    p.set_defaults(func=_cmd_history)

    p = sub.add_parser("reports", help="list the saved research reports")
    p.set_defaults(func=_cmd_reports)

    p = sub.add_parser("doorway", help="the local doorway: browsing jobs "
                                       "for other programs on this PC (Fyrn)")
    p.add_argument("--port", type=int, default=None,
                   help="port to listen on (default 18787, or "
                        "FORGE_BROWSER_DOORWAY_PORT; 0 picks a free port)")
    p.add_argument("--host", default=None,
                   help="loopback address to bind (default 127.0.0.1)")
    p.set_defaults(func=_cmd_doorway)

    p = sub.add_parser("window-read", help="read a page in the real "
                                           "browser window (starts "
                                           "the window if needed)")
    p.add_argument("url")
    p.add_argument("--max-chars", type=int, default=None,
                   help="cap the printed markdown at this many "
                        "characters (default: the window's own cap)")
    p.add_argument("--json", action="store_true")
    p.add_argument("--allow-local", action="store_true",
                   help="also read 127.0.0.1 / LAN addresses")
    p.set_defaults(func=_cmd_window_read)

    args = parser.parse_args(argv)
    # G-C1: the vault add/remove site check is scoped to the vault
    # subcommand — the old check ran for every subcommand, and the
    # memory parser defines no `site`, so `memory add` crashed
    # with AttributeError before _cmd_memory ran.
    if (args.command == "vault"
            and getattr(args, "action", "") in ("add", "remove")
            and not args.site):
        print("Forge Browser: vault add/remove need a SITE", file=sys.stderr)
        return 2
    try:
        return args.func(args)
    except BrowserError as exc:
        print(f"Forge Browser: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
