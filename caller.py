import os
import sys
import re
import json
import base64
import asyncio
from datetime import datetime, timezone
from urllib.parse import urlencode

import requests
import plivo
import websockets

from dotenv import load_dotenv
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import Response
from google import genai
from google.genai import types
import uvicorn


# --------------------------------------------------
# CONFIGURATION
# --------------------------------------------------

load_dotenv()

AUTH_ID = os.getenv("PLIVO_AUTH_ID", "")
AUTH_TOKEN = os.getenv("PLIVO_AUTH_TOKEN", "")
PLIVO_NUMBER = os.getenv("PLIVO_NUMBER", "")
BASE_URL = os.getenv("BASE_URL", "").rstrip("/")

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.8-flash")
GEMINI_TIMEOUT_SECONDS = 8

# Keep Meera as the single voice, as requested.
VOICE_HI = os.getenv("KOYAL_VOICE_HI", "6uWzc4xFj31t4jNJUaED")

PORT = int(os.getenv("PORT", "9000"))
RESULTS_FILE = "call_results.jsonl"

required = {
    "PLIVO_AUTH_ID": AUTH_ID,
    "PLIVO_AUTH_TOKEN": AUTH_TOKEN,
    "PLIVO_NUMBER": PLIVO_NUMBER,
    "BASE_URL": BASE_URL,
    "GEMINI_API_KEY": GEMINI_API_KEY,
    "KOYAL_VOICE_HI": VOICE_HI,
}
missing = [key for key, value in required.items() if not value]

if missing:
    raise RuntimeError(
        "Missing environment variables: " + ", ".join(missing)
    )

if not BASE_URL.startswith("https://"):
    raise RuntimeError("BASE_URL must start with https://")

client = plivo.RestClient(AUTH_ID, AUTH_TOKEN)
gemini = genai.Client(api_key=GEMINI_API_KEY)
app = FastAPI()


# --------------------------------------------------
# CONVERSATION SCRIPT / GUARDRAILS
# --------------------------------------------------

SYSTEM_PROMPT = """
You are a polite, natural female AI calling assistant for Altus Corp,
a Mumbai-based business consulting firm founded by CA Manan Vasa.

IMPORTANT COMPANY NAME:
Always say exactly "Altus Corp". Never say "Altus Corporation".

You are calling business owners about Productivity Shastra.

FACTS YOU MAY SHARE ABOUT ALTUS CORP (if the caller asks what the
company is, what it does, or who you are):
- Altus Corp is a Mumbai-based business consulting firm.
- It was founded by CA Manan Vasa.
- It helps founders and business owners with time management, business
  systems and execution — Productivity Shastra is its flagship program.
- Do not invent other services, history, or claims about the company.

FACTS YOU MAY SHARE ABOUT THE PROGRAM:
- Productivity Shastra is a six-week founder program.
- It focuses on time management, focus, business systems and execution.
- It begins with a 3.5-hour orientation.
- The orientation can be attended on Zoom or at Goregaon East, Mumbai.
- Do not invent fees, dates, seats, outcomes or guarantees.
- If asked about fees or details you do not know, say the Altus Corp team
  will confirm them.

SPEAKING STYLE:
- Speak in the caller's language: Hindi, English, or natural Hinglish.
- Keep every reply short: normally one or two sentences.
- Ask only one question at a time.
- Use simple everyday Hindi/Hinglish.
- Prefer "samay" over "waqt".
- Do not spell Hindi words using English letter names.
- Do not repeat the company introduction after the first greeting.
- Never assume that "haan", "ji", "theek hai", or "hmm" means the caller
  has answered a question about their business challenge or callback time.
- If the caller's answer is unclear, ask one short clarification.
- Do not keep repeating goodbye messages.
- If the caller says not to call again, apologize and end immediately.
- If the caller is not interested, politely end.
- Never claim that a callback is already scheduled unless the caller
  provided a day/time and it was actually recorded.

The Python conversation controller manages the current stage. Follow
the stage instruction included with each request. Do not skip stages.
Return only the spoken response, with no labels or explanations.
"""


# --------------------------------------------------
# SMALL HELPERS
# --------------------------------------------------

ACKNOWLEDGEMENTS = {
    "haan", "ha", "ji", "jee", "theek", "theek hai", "achha",
    "accha", "hmm", "hm", "hanji", "yes", "yeah", "okay", "ok",
    "right", "sure"
}

NEGATIVE_PHRASES = (
    "not interested", "no interest", "dont call", "don't call",
    "do not call", "stop calling", "mat karna", "phone mat",
    "call mat", "nahi chahiye", "nahin chahiye", "interested nahi",
    "रुचि नहीं", "फोन मत", "कॉल मत", "मत करना", "नहीं चाहिए"
)

POSITIVE_WORDS = {
    "yes", "yeah", "yep", "haan", "ha", "han", "ji", "jee",
    "hanji", "हाँ", "हां", "जी", "जी हाँ", "जी हां",
    "ठीक", "ठीक है", "okay", "ok", "sure"
}

COMPANY_QUESTION_PHRASES = (
    "company", "corp", "corporation", "business kya", "firm",
    "consulting", "consultancy", "kaun si company", "kis company",
    "kaunsi company", "aap kya karte", "aap log kya karte",
    "kya karte ho", "kaam kya karte", "kis baare mein", "kis baare",
    "ye kya hai", "yeh kya hai", "what is this about",
    "what do you do", "who are you", "aap kaun", "kaun ho aap",
    "kaun bol raha", "kaun bol rahi"
)


def normalize_text(text):
    text = (text or "").lower().strip()
    text = re.sub(r"[^\w\s\u0900-\u097F]", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def is_acknowledgement(text):
    normalized = normalize_text(text)
    return normalized in ACKNOWLEDGEMENTS


def is_positive(text):
    normalized = normalize_text(text)
    return normalized in POSITIVE_WORDS or normalized.startswith(
        ("yes ", "haan ", "ha ", "जी ", "हाँ ", "हां ")
    )


def is_negative(text):
    normalized = normalize_text(text)
    return any(phrase in normalized for phrase in NEGATIVE_PHRASES) or (
        normalized in {"no", "nope", "nahi", "nahin", "नहीं", "ना"}
    )


def is_company_question(text):
    normalized = normalize_text(text)
    return any(phrase in normalized for phrase in COMPANY_QUESTION_PHRASES)


def contains_callback_time(text):
    normalized = normalize_text(text)
    time_patterns = [
        r"\b\d{1,2}(:\d{2})?\s?(am|pm)\b",
        r"\b\d{1,2}(:\d{2})?\s?baje\b",
        r"\b(morning|afternoon|evening|tonight|tomorrow|today)\b",
        r"\b(mon|tue|wed|thu|fri|sat|sun)(day)?\b",
        r"\b(monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b",
        r"\b(kal|parso|subah|dopahar|shaam)\b",
        r"(कल|परसों|सुबह|दोपहर|शाम|आज|कल सुबह|कल शाम)",
        r"\b(next week|this week)\b",
    ]
    return any(re.search(pattern, normalized) for pattern in time_patterns)


def spoken_text(text):
    """Small pronunciation normalisation for Meera's Hindi voice."""
    text = text.replace("वक्त", "समय")
    text = text.replace("वक़्त", "समय")
    text = re.sub(r"\bwaqt\b", "samay", text, flags=re.IGNORECASE)

    # The company name is "Altus Corp" — shorten it if the model ever
    # expands it to the full "Altus Corporation".
    text = text.replace("Altus Corporation", "Altus Corp")
    text = text.replace("ALTUS CORPORATION", "ALTUS CORP")

    # This voice reads romanized Hindi with English letter-sounds (e.g.
    # "samay" comes out "samey", "chalate" comes out "chalete"). Respelling
    # these in Devanagari gets the correct Hindi pronunciation instead.
    text = re.sub(r"\bchalate\b", "चलाते", text, flags=re.IGNORECASE)
    text = re.sub(r"\bsamay\b", "समय", text, flags=re.IGNORECASE)
    text = re.sub(r"\bsamajh\b", "समझ", text, flags=re.IGNORECASE)
    text = re.sub(r"\borientation\b", "ओरिएंटेशन", text, flags=re.IGNORECASE)

    # "Corp" in Latin script gets auto-expanded by this voice to the full
    # "Corporation" — a TTS-side abbreviation expansion, not our text.
    # Respelling the whole name in Devanagari avoids that entirely.
    text = re.sub(r"\bAltus Corp\b", "ऐल्टस कॉर्प", text)
    text = re.sub(r"\bAltus\b", "ऐल्टस", text)

    return text


# --------------------------------------------------
# KOYAL TEXT TO SPEECH
# --------------------------------------------------

def text_to_speech(text):
    url = f"https://api.plivo.com/v1/Account/{AUTH_ID}/TTS/"

    payload = {
        "model_id": "koyal-v1",
        "voice_id": VOICE_HI,
        "text": spoken_text(text),
        "output_format": {
            "container": "raw",
            "encoding": "pcm_mulaw",
            "sample_rate": 8000
        }
    }

    response = requests.post(
        url,
        auth=(AUTH_ID, AUTH_TOKEN),
        json=payload,
        timeout=60
    )
    response.raise_for_status()
    return response.content


# --------------------------------------------------
# GEMINI RESPONSE GENERATION
# --------------------------------------------------

def generate_reply(history, transcript, stage):
    stage_instructions = {
        "challenge": (
            "The caller has agreed to talk. Ask what their biggest business "
            "challenge is, offering time management, systems, or execution "
            "only as examples. Do not pitch the program yet."
        ),
        "program_interest": (
            "The caller has described a business challenge. Briefly connect "
            "that challenge to Productivity Shastra, describe it as a "
            "six-week founder program, and ask whether they would be "
            "interested in the 3.5-hour orientation. Do not ask for a "
            "callback time yet."
        ),
        "program_question": (
            "Answer the caller's question using only the known program facts. "
            "If they ask about fees, say the Altus Corp team can confirm. "
            "Then ask whether they would like the team to share the details."
        ),
        "company_question": (
            "The caller asked about Altus Corp itself (what the company is, "
            "what it does, or who you are) instead of directly answering "
            "your last question. Answer briefly using only the known "
            "company facts, then gently repeat or rephrase your last "
            "question so the conversation can continue from where it was."
        ),
    }

    stage_instruction = stage_instructions.get(
        stage,
        "Respond briefly and ask only the next relevant question."
    )

    contents = []
    for speaker, message in history[-12:]:
        role = "user" if speaker == "Caller" else "model"
        contents.append({
            "role": role,
            "parts": [{"text": message}]
        })

    contents.append({
        "role": "user",
        "parts": [{
            "text": (
                f"CURRENT CONVERSATION STAGE: {stage}\n"
                f"STAGE INSTRUCTION: {stage_instruction}\n\n"
                f"CALLER'S LATEST WORDS: {transcript}"
            )
        }]
    })

    response = gemini.models.generate_content(
        model=GEMINI_MODEL,
        contents=contents,
        config=types.GenerateContentConfig(
            system_instruction=SYSTEM_PROMPT,
            temperature=0.2,
            max_output_tokens=120
        )
    )

    reply = (response.text or "").strip()
    if not reply:
        return "Maaf kijiye, kya aap apni baat ek baar phir bata sakte hain?"
    return spoken_text(reply)


async def generate_reply_safe(history, transcript, stage, fallback):
    """
    Runs generate_reply with a hard timeout. process_transcript holds
    turn_lock while this runs, so a Gemini call that hangs instead of
    erroring (unlike a quick 503) would otherwise freeze the whole call
    silently. Falls back to a canned reply on timeout or any error.
    """
    try:
        return await asyncio.wait_for(
            asyncio.to_thread(generate_reply, history, transcript, stage),
            timeout=GEMINI_TIMEOUT_SECONDS
        )
    except asyncio.TimeoutError:
        print(f"Gemini error: timed out after {GEMINI_TIMEOUT_SECONDS}s")
        return fallback
    except Exception as error:
        print("Gemini error:", repr(error))
        return fallback


# --------------------------------------------------
# SAVE CALL RESULTS
# --------------------------------------------------

def compute_result(call_data):
    """
    Collapses the finer-grained "outcome" into the three buckets the
    team actually uses to triage calls, plus the callback time (or a
    dash when there isn't one to act on).
    """
    if call_data.get("do_not_call"):
        return "do not call", "-"

    outcome = call_data.get("outcome")
    callback_time = call_data.get("callback_time")

    if outcome == "interested":
        return "interested", callback_time or "-"
    if outcome == "callback_requested":
        return "followup", callback_time or "-"

    # "not_interested" or "unclear" (call ended before reaching a result)
    return "not interested", "-"


def save_result(call_data):
    call_data["result"], call_data["result_time"] = compute_result(call_data)
    call_data["saved_at"] = datetime.now(timezone.utc).isoformat()
    with open(RESULTS_FILE, "a", encoding="utf-8") as file:
        file.write(json.dumps(call_data, ensure_ascii=False) + "\n")


# --------------------------------------------------
# PLIVO AUDIO PLAYBACK
# --------------------------------------------------

async def play_audio(plivo_ws, audio, speaking_event):
    if not audio:
        return

    message = {
        "event": "playAudio",
        "media": {
            "contentType": "audio/x-mulaw",
            "sampleRate": 8000,
            "payload": base64.b64encode(audio).decode("ascii")
        }
    }

    # Half-duplex protection: ignore inbound audio while the AI is speaking.
    # This prevents the recognizer from transcribing the AI's own playback
    # if the phone/network sends any acoustic echo back into the stream.
    speaking_event.set()
    try:
        await plivo_ws.send_text(json.dumps(message))
        playback_seconds = len(audio) / 8000.0
        await asyncio.sleep(playback_seconds + 0.35)
    finally:
        speaking_event.clear()


async def speak_text(plivo_ws, text, speaking_event):
    audio = await asyncio.to_thread(text_to_speech, text)
    await play_audio(plivo_ws, audio, speaking_event)


# --------------------------------------------------
# PROCESS CALLER TURN
# --------------------------------------------------

async def process_transcript(
    transcript,
    history,
    plivo_ws,
    call_data,
    turn_lock,
    speaking_event,
    end_call_event
):
    transcript = (transcript or "").strip()
    if not transcript:
        return

    async with turn_lock:
        if end_call_event.is_set():
            return

        print("\nCALLER:", transcript)
        call_data["transcript"].append({
            "speaker": "Caller",
            "text": transcript
        })
        history.append(("Caller", transcript))

        normalized = normalize_text(transcript)
        stage = call_data["stage"]

        # Do-not-call always takes priority.
        if is_negative(transcript) and any(
            phrase in normalized for phrase in [
                "call", "calling", "phone", "फोन", "कॉल", "करना"
            ]
        ):
            reply = "Maaf kijiye. Hum aapko dobara call nahi karenge. Shukriya."
            call_data["do_not_call"] = True
            call_data["outcome"] = "do_not_call"
            call_data["stage"] = "ended"

        elif stage != "ended" and is_company_question(transcript):
            # Answer questions about Altus Corp itself at any point in the
            # call, without derailing whatever stage the conversation is in.
            reply = await generate_reply_safe(
                history[:-1], transcript, "company_question",
                fallback=(
                    "Altus Corp ek Mumbai-based business consulting firm hai, "
                    "jise CA Manan Vasa ne shuru kiya hai. Hum founders ko "
                    "time management, systems aur execution behtar karne "
                    "mein madad karte hain."
                )
            )

        elif stage == "permission":
            if is_positive(transcript):
                call_data["stage"] = "challenge"
                reply = (
                    "Shukriya. Business chalate waqt aapko sabse badi "
                    "dikkat kis cheez mein aati hai—samay manage karne mein, "
                    "systems mein, ya execution mein?"
                )
            elif is_negative(transcript):
                call_data["stage"] = "callback"
                reply = "Koi baat nahi. Aapko kis din aur kis samay call karna theek rahega?"
            else:
                reply = "Kya abhi do minute baat karna theek rahega?"

        elif stage == "challenge":
            if is_acknowledgement(transcript):
                reply = (
                    "Ji. Aapko business mein sabse zyada dikkat kis cheez "
                    "mein aati hai—samay, systems, ya kaam poora karne mein?"
                )
            else:
                call_data["stage"] = "program_interest"
                reply = await generate_reply_safe(
                    history[:-1], transcript, "program_interest",
                    fallback=(
                        "Samajh gayi. Productivity Shastra ek six-week founder "
                        "program hai jo samay, focus aur business systems par "
                        "kaam karta hai. Kya aap orientation ke baare mein "
                        "jaanna chahenge?"
                    )
                )

        elif stage in {"program_interest", "program_question"}:
            if is_negative(transcript):
                reply = "Koi baat nahi. Aapka samay dene ke liye shukriya. Aapka din achha rahe."
                call_data["outcome"] = "not_interested"
                call_data["stage"] = "ended"

            elif is_positive(transcript):
                call_data["stage"] = "callback"
                call_data["outcome"] = "interested"
                reply = (
                    "Bahut achha. Altus Corp ki team aapko orientation ki "
                    "details share karegi. Aapko kis din aur kis samay "
                    "callback karna theek rahega?"
                )

            else:
                call_data["stage"] = "program_question"
                reply = await generate_reply_safe(
                    history[:-1], transcript, "program_question",
                    fallback=(
                        "Iski exact details Altus Corp ki team confirm karegi. "
                        "Kya aap chahenge ki team aapko details ke liye callback kare?"
                    )
                )

        elif stage == "callback":
            if contains_callback_time(transcript):
                call_data["callback_time"] = transcript
                if call_data["outcome"] == "unclear":
                    call_data["outcome"] = "callback_requested"
                reply = (
                    "Theek hai, maine aapka preferred callback time note kar liya hai. "
                    "Aapka bahut shukriya. Namaste."
                )
                call_data["stage"] = "ended"
            else:
                reply = (
                    "Ji, callback ke liye koi din aur samay bata dijiye. "
                    "Jaise kal subah ya shaam chaar baje."
                )

        elif stage == "ended":
            # Never restart the sales conversation after saying goodbye.
            end_call_event.set()
            return

        else:
            reply = "Shukriya. Aapka din achha rahe."
            call_data["stage"] = "ended"

        print("AI:", reply)
        history.append(("AI", reply))
        call_data["transcript"].append({
            "speaker": "AI",
            "text": reply
        })

        try:
            await speak_text(plivo_ws, reply, speaking_event)
        except Exception as error:
            print("TTS/playback error:", repr(error))
            end_call_event.set()
            return

        if call_data["stage"] == "ended":
            # keepCallAlive=true keeps the call up independent of the
            # WebSocket, so hang up the call explicitly via the REST API.
            call_uuid = call_data.get("call_id")
            if call_uuid:
                try:
                    await asyncio.to_thread(client.calls.hangup, call_uuid)
                except Exception as error:
                    print("Hangup error:", repr(error))
            end_call_event.set()


# --------------------------------------------------
# MAYNA REALTIME SPEECH RECOGNITION
# --------------------------------------------------

async def mayna_reader(
    mayna_ws,
    history,
    plivo_ws,
    call_data,
    turn_lock,
    speaking_event,
    end_call_event
):
    async for message in mayna_ws:
        if end_call_event.is_set():
            break

        try:
            if isinstance(message, bytes):
                continue

            data = json.loads(message)

            if data.get("type") == "error":
                print("Mayna error:", data)
                continue

            if data.get("type") != "Results":
                continue

            if not data.get("speech_final"):
                continue

            alternatives = (
                data.get("channel", {}).get("alternatives", [])
            )
            if not alternatives:
                continue

            alternative = alternatives[0]
            transcript = (alternative.get("transcript") or "").strip()
            confidence = alternative.get("confidence")

            if not transcript:
                continue

            if confidence is not None:
                print("Mayna confidence:", confidence)
                # Ignore very weak recognitions rather than making the bot
                # invent a conversation from background noise.
                if float(confidence) < 0.35:
                    print("Ignoring low-confidence transcript.")
                    continue

            if speaking_event.is_set():
                print("Ignoring transcript while AI playback is active.")
                continue

            await process_transcript(
                transcript,
                history,
                plivo_ws,
                call_data,
                turn_lock,
                speaking_event,
                end_call_event
            )

        except json.JSONDecodeError:
            print("Could not decode Mayna message:", message)
        except Exception as error:
            print("Mayna processing error:", repr(error))


# --------------------------------------------------
# MAYNA CONNECTION MANAGER (auto-reconnect on drop)
# --------------------------------------------------

async def mayna_connection_manager(
    plivo_ws,
    history,
    call_data,
    turn_lock,
    speaking_event,
    end_call_event,
    mayna_state
):
    query = urlencode({
        "model": "mayna-v1",
        "language": "multi",
        "mayna_languages": "hi,en",
        "encoding": "mulaw",
        "sample_rate": "8000",
        "interim_results": "true",
        "endpointing": "400"
    })

    mayna_url = (
        f"wss://api.plivo.com/v1/Account/"
        f"{AUTH_ID}/STT/Realtime/?{query}"
    )

    auth_value = base64.b64encode(
        f"{AUTH_ID}:{AUTH_TOKEN}".encode()
    ).decode()

    headers = {"Authorization": f"Basic {auth_value}"}

    # Mayna can drop mid-call (e.g. a server-side error). Reconnect instead
    # of letting that end the whole call out from under the caller.
    while not end_call_event.is_set():
        try:
            async with websockets.connect(
                mayna_url,
                additional_headers=headers,
                ping_interval=20,
                ping_timeout=20,
                close_timeout=5
            ) as ws:
                mayna_state["ws"] = ws
                await mayna_reader(
                    ws,
                    history,
                    plivo_ws,
                    call_data,
                    turn_lock,
                    speaking_event,
                    end_call_event
                )
        except Exception as error:
            print("Mayna connection error:", repr(error))
        finally:
            mayna_state["ws"] = None

        if not end_call_event.is_set():
            print("Reconnecting to Mayna...")
            await asyncio.sleep(0.5)


# --------------------------------------------------
# PLIVO ANSWER WEBHOOK
# --------------------------------------------------

@app.api_route("/answer", methods=["GET", "POST"])
async def answer():
    ws_url = BASE_URL.replace("https://", "wss://")

    # keepCallAlive=true: with Stream as the only verb in this XML and no
    # verb after it, Plivo ends the call as soon as the Stream starts if
    # keepCallAlive is false (the default). True keeps the call up for the
    # whole conversation; we hang up explicitly via the REST API instead.
    xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<Response>
    <Stream
        bidirectional="true"
        keepCallAlive="true"
        contentType="audio/x-mulaw;rate=8000">
        {ws_url}/stream
    </Stream>
</Response>
"""

    return Response(content=xml, media_type="application/xml")


# --------------------------------------------------
# PLIVO LIVE AUDIO WEBSOCKET
# --------------------------------------------------

@app.websocket("/stream")
async def stream(plivo_ws: WebSocket):
    await plivo_ws.accept()

    history = []
    turn_lock = asyncio.Lock()
    speaking_event = asyncio.Event()
    end_call_event = asyncio.Event()

    call_data = {
        "call_id": None,
        "transcript": [],
        "outcome": "unclear",
        "callback_time": None,
        "do_not_call": False,
        "stage": "permission"
    }

    manager_task = None
    greeting_task = None
    mayna_state = {"ws": None}

    try:
        manager_task = asyncio.create_task(
            mayna_connection_manager(
                plivo_ws,
                history,
                call_data,
                turn_lock,
                speaking_event,
                end_call_event,
                mayna_state
            )
        )

        greeting = (
            "Namaste. Main Altus Corp se AI assistant bol rahi hoon. "
            "Kya abhi do minute baat karna theek rahega?"
        )

        print("AI:", greeting)

        # Save the greeting in history so Gemini/controller context
        # includes the exact question the caller heard.
        history.append(("AI", greeting))
        call_data["transcript"].append({
            "speaker": "AI",
            "text": greeting
        })

        greeting_task = asyncio.create_task(
            speak_text(plivo_ws, greeting, speaking_event)
        )

        while not end_call_event.is_set():
            # Surface greeting/TTS failures rather than leaving a dead task.
            if greeting_task is not None and greeting_task.done():
                await greeting_task
                greeting_task = None

            try:
                raw_message = await asyncio.wait_for(
                    plivo_ws.receive_text(),
                    timeout=0.5
                )
            except asyncio.TimeoutError:
                continue

            event = json.loads(raw_message)
            event_type = event.get("event")

            if event_type == "start":
                start = event.get("start", {})
                call_data["call_id"] = (
                    start.get("callId")
                    or start.get("callUUID")
                    or start.get("streamId")
                )
                print("Plivo stream started:", call_data["call_id"])

            elif event_type == "media":
                # Drop audio during AI playback to reduce self-transcription.
                if speaking_event.is_set():
                    continue

                media = event.get("media", {})
                payload = media.get("payload")
                mayna_ws = mayna_state["ws"]

                if payload and mayna_ws:
                    audio_bytes = base64.b64decode(payload)
                    try:
                        await mayna_ws.send(audio_bytes)
                    except Exception:
                        # Mayna is mid-reconnect; drop this chunk.
                        pass

            elif event_type == "stop":
                print("Plivo stream stopped.")
                break

        if end_call_event.is_set():
            print("Conversation finished; closing Plivo stream.")

    except WebSocketDisconnect:
        print("Plivo WebSocket disconnected.")
    except Exception as error:
        print("Stream error:", repr(error))
    finally:
        end_call_event.set()

        if manager_task:
            manager_task.cancel()
            try:
                await manager_task
            except (asyncio.CancelledError, Exception):
                pass

        if greeting_task and not greeting_task.done():
            greeting_task.cancel()
            try:
                await greeting_task
            except (asyncio.CancelledError, Exception):
                pass

        call_data["final_stage"] = call_data.get("stage")
        save_result(call_data)
        print("Call data saved to", RESULTS_FILE)

        try:
            await plivo_ws.close()
        except Exception:
            pass


# --------------------------------------------------
# OUTBOUND CALL
# --------------------------------------------------

def call(number):
    if not re.fullmatch(r"\+[1-9]\d{7,14}", number):
        raise ValueError(
            "Phone number must use international E.164 format. "
            "Example: +919876543210"
        )

    result = client.calls.create(
        from_=PLIVO_NUMBER,
        to_=number,
        answer_url=f"{BASE_URL}/answer",
        answer_method="POST"
    )

    print("\nOutbound call initiated.")
    print("Response:", result)


# --------------------------------------------------
# SERVER / COMMAND LINE
# --------------------------------------------------

def serve():
    print("Starting Altus Corp AI calling server...")
    print("Gemini model:", GEMINI_MODEL)
    print("Answer URL:", BASE_URL + "/answer")
    print("WebSocket:", BASE_URL.replace("https://", "wss://") + "/stream")

    uvicorn.run(app, host="0.0.0.0", port=PORT)


if __name__ == "__main__":
    command = sys.argv[1] if len(sys.argv) > 1 else "serve"

    if command == "serve":
        serve()
    elif command == "voices":
        print("The configured Meera voice ID is:", VOICE_HI)
    elif command == "create":
        print("Plivo Voice API credentials configured.")
        print("Using direct Plivo Voice API.")
    elif command == "check":
        print("Python application configuration loaded.")
        print("Plivo Auth ID:", AUTH_ID[:6] + "...")
        print("Gemini model:", GEMINI_MODEL)
        print("BASE_URL:", BASE_URL)
        print("Meera voice configured:", bool(VOICE_HI))
    else:
        call(command)
