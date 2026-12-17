# Talent AI — Flask Event-driven Talent Extraction Demo

## Features
- Registration, login and logout with Werkzeug password hashing.
- Resume upload (PDF, DOCX, TXT), background event queue, text extraction and basic skill detection.
- Candidate dashboard and profile list.
- Service plans, cart, demo checkout and order history.
- Optional AWS integrations: DynamoDB event storage and SNS notifications using `boto3`.
- SQLite local persistence; internal CSS in HTML templates; responsive layout.

## Run locally (Windows PowerShell)
```powershell
cd TalentAI
py -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
$env:FLASK_SECRET_KEY = "replace-with-a-long-random-secret"
py app.py
```
Open http://127.0.0.1:5000

## Run locally (macOS/Linux)
```bash
cd TalentAI
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
export FLASK_SECRET_KEY="$(python -c 'import secrets; print(secrets.token_hex(32))')"
python app.py
```

## AWS preparation
Set environment variables:
- `AWS_REGION` (example: `ap-south-1`)
- `DYNAMODB_EVENTS_TABLE` (existing DynamoDB table; partition key `event_id` as String)
- `AWS_SNS_TOPIC_ARN` (existing SNS topic ARN)
- `FLASK_SECRET_KEY` (strong random secret)
- `DATABASE_PATH` (optional SQLite path)

Use an EC2 instance profile / IAM role rather than storing AWS access keys in source code. The role needs only the required actions, typically `dynamodb:PutItem` on the event table and `sns:Publish` on the SNS topic. Install dependencies on EC2 and run behind Nginx + Gunicorn. Example:
```bash
gunicorn --workers 2 --bind 127.0.0.1:8000 app:app
```
The app's built-in development server is for local testing only. For production, use Gunicorn and a process manager (systemd).

## Important implementation notes
- The event queue is an in-process demonstration. For a production distributed event-driven system, use SQS/EventBridge + worker service (or Lambda), durable storage, retries and a dead-letter queue.
- SQLite is suitable for local demo/single-instance testing. For multi-instance production, use DynamoDB or managed relational storage for user, candidate and order data.
- Checkout is simulated; no payment gateway is connected.
- Resume text extraction is basic and skill matching is keyword-based, not an AI/LLM model. Add consent, retention controls, malware scanning, encryption and access auditing before handling real candidate data.
- Set a strong `FLASK_SECRET_KEY`, HTTPS, secure cookie settings, CSRF protection, rate limiting and production logging before public deployment.
