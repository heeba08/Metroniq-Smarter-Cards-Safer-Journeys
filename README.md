# Metroniq — Smarter Cards, Safer Journeys

A web-based metro-card management prototype built around card information, wallet activity, lost-card protection, replacement workflows, and digital ticket demonstrations.

> **Academic prototype:** Recharges, journeys, fares, and ticket purchases are simulated. The application does not connect to a real bank, UPI application, payment gateway, physical metro card, or live metro operator.

## Features

- User registration, login, and account dashboard
- Metro-card creation, details, balance, and status
- Simulated UPI recharge flow (no real payment is made)
- Simulated Bengaluru Purple and Green Line journey records and fare deductions
- Lost-card reporting, PIN verification, and card blocking
- Wallet transfers and replacement-card workflow
- Transaction history, notifications, and security-event records
- QR-based demo tickets and administrator ticket validation
- Admin dashboard for users, cards, transactions, and security events
- Light/dark theme and English, Kannada, and Hindi interface preferences
- Input validation, password/PIN hashing, CSRF checks, and account-based access controls

## Technology stack

| Layer | Technologies |
|---|---|
| Backend | Python, Flask |
| Database | SQLite, Flask-SQLAlchemy, SQLAlchemy |
| Frontend | HTML, CSS, JavaScript, Bootstrap 5, Jinja2 |
| UI utilities | Bootstrap Icons, Chart.js |
| QR tickets | qrcode |

## Project structure

```text
Metroniq/
├── app/
│   ├── admin/
│   ├── api/
│   ├── auth/
│   ├── main/
│   ├── static/
│   ├── templates/
│   ├── models.py
│   ├── services.py
│   ├── stations.py
│   └── utils.py
├── tests/
├── config.py
├── requirements.txt
├── run.py
└── README.md
```

## Run locally

### 1. Install Python

Use Python 3.9 or later.

### 2. Create and activate a virtual environment

**Windows**
```powershell
py -m venv .venv
.venv\\Scripts\\activate
```

**macOS / Linux**
```bash
python3 -m venv .venv
source .venv/bin/activate
```

### 3. Install dependencies

```bash
pip install -r requirements.txt
```

### 4. Configure and start

Set a unique secret key before running outside a local demonstration:

**PowerShell**
```powershell
$env:SECRET_KEY = "replace-with-a-long-random-secret"
python run.py
```

**macOS / Linux**
```bash
export SECRET_KEY="replace-with-a-long-random-secret"
python run.py
```

Open `http://127.0.0.1:5000` in your browser. The SQLite database is created by the application on first run.

## Demo notes

- The in-site recharge is a simulation. Do not enter a real UPI PIN or payment credentials.
- The demo payment PIN described in the source README is `123456`; it is only for the simulated flow.
- The application seeds a demonstration administrator account in the current source. Its credentials are documented in the source README/configuration and must be changed or removed before any public deployment. Do not reuse demo credentials in a real service.
- The fare calculation and station catalogue are for demonstration only and are not official metro fares or a live route service.

## Testing

Run the included workflow tests with:

```bash
python -m unittest discover -s tests
```

## Limitations and future scope

This prototype does not perform real payments, deactivate physical cards, or communicate with metro operator systems. Possible future work includes approved metro-service API integration, a real payment provider, and production-grade deployment and monitoring.

## Project information

**Project:** Metroniq: Smarter Cards, Safer Journeys  
**Domain:** Smart Transportation / Metro Card Management  
**Implementation:** Python, Flask, SQLite, SQLAlchemy, HTML, CSS, JavaScript, Bootstrap, Jinja2  
**Academic project team:** Heeba Ramya R and Janhavi  
