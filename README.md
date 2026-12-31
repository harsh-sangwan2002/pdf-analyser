# PDF Analyser

Upload a PDF. The site reads it, tells you what it is and what matters in it, and then answers questions you type or say, in its own words. Each answer links to the pages behind it.

- **Any PDF:** asks are understood by meaning, not matching words: "can I list it on Airbnb?" finds the clause on subletting. It also looks up labelled values ("what is the agreement number") and lists every date, amount, email address, phone number, link or percentage.
- **Bank statements:** recognised automatically. Ask "how much did Ravi send me in March?" or "am I spending more than I earn?", or filter the transactions as a table and download them as CSV.
- **Scans and locked files:** scanned pages are read with OCR. Password-protected PDFs ask for their password.
- **Voice:** press the microphone and speak. Works in Chrome, Edge and Safari, on `localhost` or over HTTPS.

## Run it

```sh
./start.sh
```

Needs [uv](https://docs.astral.sh/uv/) and Node.js 22+. Opens on http://127.0.0.1:8000. Accounts and files are kept in `data/`. The first start downloads a search model (34 MB) and, on a Mac with Apple Silicon, a language model (1.7 GB) into `models/`.

## Who writes the answers

| | Runs | Good for |
|---|---|---|
| **Fine-tuned small model** (Qwen3 0.6B) | On any processor, through llama.cpp. Used by the live site and the Docker image | Short, direct questions, at no cost |
| **Qwen3.5 2B** (default on Apple Silicon) | On this computer. No document text leaves it | Trying it out, a few people, private files |
| **Claude** | Anthropic's API | Many people at once, long or difficult documents, answers you need to rely on |
| None | | Statement questions, lookups and search still work; other questions show the closest passages |

The two local models answer **one question at a time**, and everyone else waits in line. They are small and sometimes misread a clause, so check the linked page. Figures from bank statements do not depend on them: those come from the database.

Claude is used as soon as there are credentials (`ANTHROPIC_API_KEY` in `.env`, or `ant auth login`). It is then sent text from each uploaded document to describe it, and from the document you ask about. The default model, Claude Opus 5.6, requires 30-day data retention at Anthropic. Set `CLAUDE_MODEL` to change it.

## The trained models

[training/](training/) holds everything needed to repeat the training. The finished models are attached to this repository's [releases](../../releases), and `python -m app.models` downloads them and checks them against a fingerprint.

**Search model.** Finds the passage that answers a question. Tested on 800 questions about documents it never saw in training, choosing among all passages of the right document:

| Right passage is | Original | Fine-tuned |
|---|---|---|
| first, public-service pages | 35.5% | **41.0%** |
| in the first five, public-service pages | 86.2% | **89.5%** |
| first, encyclopedia articles | 55.2% | **60.8%** |
| in the first five, encyclopedia articles | 88.8% | **91.5%** |

**Answer model.** Writes the reply from the passages that were found. Tested on 120 questions about documents it never saw in training, 80 that the text answers and 40 that it does not. Both models are compressed the same way (Q4_K_M):

| | Original | Fine-tuned |
|---|---|---|
| Gives an answer when the text has one | 27.5% | **96.3%** |
| Says so when the text has no answer | **100%** | 92.5% |
| Answers containing a figure that is not in the text | 0% | 0% |
| Word overlap with the answer a person wrote (0 to 1) | 0.17 | **0.52** |

The original is cautious because it turns down most questions, including easy ones. Lighter compression (Q8_0) lifts it to 45%, and the fine-tuned model to 100%, but takes about 240 MB more memory. Giving an answer is not the same as being right: this is a very small model and it still misreads some passages, so every answer links to its page.

Training data: [MultiDoc2Dial](https://doc2dial.github.io/multidoc2dial/), [Dolly 15k](https://huggingface.co/datasets/databricks/databricks-dolly-15k) (CC BY-SA 3.0) and [SQuAD 2.0](https://rajpurkar.github.io/SQuAD-explorer/) (CC BY-SA 4.0). No uploaded document is ever used for training. The prepared sets can be downloaded as [training-data.zip](../../releases/tag/training-data-1). The base models are [bge-small-en-v1.5](https://huggingface.co/BAAI/bge-small-en-v1.5) (MIT) and [Qwen3 0.6B](https://huggingface.co/Qwen/Qwen3-0.6B) (Apache 2.0).

```sh
cd training && uv sync
.venv/bin/python prepare.py                      # download the data and build the training sets
.venv/bin/python train_search.py                 # about 15 minutes on an 8 GB Mac
.venv/bin/python train_answers.py --minutes 30   # Apple silicon only
```

[train_answers.py](training/train_answers.py) explains how to pack the answer model for llama.cpp and compare it with the original.

## Put it online

### On Vercel

[vercel.json](vercel.json) describes one project with two parts: the website, and the backend as a container built from the [Dockerfile](Dockerfile). The container keeps nothing, so accounts and text live in a [Turso](https://turso.tech) database and PDFs in a private Vercel Blob store. All of it fits the free plans.

```sh
vercel link
vercel blob create-store pdf-analyser-files --access private
vercel integration add tursocloud/database
vercel deploy --prod
```

The backend reads `TURSO_DATABASE_URL`, `TURSO_AUTH_TOKEN` and `BLOB_READ_WRITE_TOKEN`, which those commands set. The free plan sleeps when nobody visits, so the first answer after a quiet spell takes longer.

### On your own server

```sh
docker run -p 8000:8000 -v pdfdata:/data -e COOKIE_SECURE=1 ghcr.io/harsh-sangwan2002/pdf-analyser
```

That image is built from the [Dockerfile](Dockerfile) on every change. To build your own: `docker build -t pdf-analyser .`

Put an HTTPS proxy (Caddy, nginx, a cloud load balancer) in front, keep the `Host` header, allow uploads of `MAX_UPLOAD_MB`, and set `COOKIE_SECURE=1`. Voice input and safe sign-in both need HTTPS.

### Not included

Email verification and encryption of `data/` (use an encrypted disk). A locked PDF is stored unlocked after its password is entered. `SIGNUPS_OPEN=0` closes registration.

## Settings

| Variable | Default | |
|---|---|---|
| `WEB_WORKERS`, `PDF_WORKERS` | half the CPU cores, 2 to 4; 2 with a local model and under 12 GB of memory | More PDF workers shorten the wait when many people upload together |
| `MAX_UPLOAD_MB`, `MAX_PAGES` | 200, 5000 (30, 1000 on Vercel) | Per file |
| `MAX_OCR_PAGES` | 300 (25 on Vercel) | Scanned pages read per file |
| `JOB_TIMEOUT_S` | 1200 (240 on Vercel) | A file that takes longer is stopped |
| `AI_QUESTIONS_PER_HOUR` | 60 | Per user, to cap Claude costs |
| `CLAUDE_MODEL`, `CLAUDE_EFFORT` | `claude-opus-5-6`, `low` | |
| `LOCAL_MODEL` | `1` | `0` turns the local language model off |
| `LLAMA_SERVER`, `LOCAL_ENGINE` | | Path to llama.cpp's `llama-server`, and `tuned` to use the fine-tuned model on a Mac too |
| `TURSO_DATABASE_URL`, `TURSO_AUTH_TOKEN` | | Keep the database in Turso instead of `data/` |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD` | port 465 | The mail account that sends password reset links. Without one, "Forgot your password?" is not shown |
| `MAIL_FROM` | `SMTP_USER` | The address those emails come from |
| `SITE_URL` | `http://127.0.0.1:8000` | Address of your site, used in those emails. Required on Vercel |
| `DATA_DIR`, `MODELS_DIR`, `HOST`, `PORT` | `data/`, `models/`, `127.0.0.1`, `8000` | |
| `BRAIN_PORT` | `PORT` + 1 | The model process. Reachable only from this machine |

## How it works

```
browser ──► web workers (FastAPI) ──► SQLite (WAL, full-text index) ◄── PDF workers (pdfium, OCR)
                 │                                   ▲
                 └──► model process ─────────────────┘
                      search by meaning, summaries, local answers
```

- Uploads stream to disk and join a queue in the database. PDF workers are separate processes, so a bad file cannot slow or crash the site. Unfinished jobs survive a restart.
- Bank rows are replayed against the printed running balance. Rows that disagree are flagged, never hidden. Money is stored as whole paise or cents.
- Plain questions are translated to exact filters by [nlq.py](backend/app/nlq.py), which refuses to answer if any word is not understood. Totals always come from SQL, including the ones Claude reports.
- The local model never does arithmetic. [ai.py](backend/app/ai.py) checks every figure it writes against the document and the question. An answer with a figure found in neither is written again, and a sentence that still has one is removed.
- Page links come from quotes that were actually found in the document.
- The browser draws the PDF and fetches only the parts it shows.

On Vercel there are no waiting workers. The browser sends the PDF straight to storage, then asks the backend to read it, and [cloud.py](backend/app/cloud.py) makes sure only one request reads each file and that another takes over if it dies. [remote.py](backend/app/remote.py) and [storage.py](backend/app/storage.py) stand in for the local database and folder.

## Test it

```sh
cd backend && uv sync
.venv/bin/pytest -q -n 4
DATA_DIR=/tmp/pdf-loadtest PORT=8765 .venv/bin/python -m app      # in one terminal
.venv/bin/python -m scripts.loadtest --users 150 --url http://127.0.0.1:8765   # in another
```
