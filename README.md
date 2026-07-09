# OEE Universal Analyzer

A Streamlit dashboard for tracking Overall Equipment Effectiveness (OEE) across production machines, floors, and shifts. It reads directly from a PostgreSQL database and calculates availability, performance, and quality metrics for each shift, then rolls them up into trend charts, bottleneck alerts, and loss breakdowns.

This project was built to replace manual OEE spreadsheets on the shop floor with something that updates automatically as new shift data comes in.

## What it does

- Calculates OEE per shift using the standard formula (Availability × Performance × Quality)
- Flags machines where cycle time exceeds takt time, so bottlenecks are visible immediately instead of buried in a spreadsheet
- Breaks total losses down into the Six Big Losses categories (breakdowns, changeovers, speed loss, scrap, rework), measured in minutes
- Shows OEE trends over time, by machine and by floor
- Compares each machine against world-class benchmarks (85% OEE, 90% availability, 95% performance, 99% quality)
- Filters by company, floor, or machine
- Reads data straight from PostgreSQL — there's no file upload step, so the dashboard always reflects what's currently in the database

## Stack

- Streamlit for the UI
- PostgreSQL for storage
- SQLAlchemy for the database connection
- Plotly for charts
- pandas for the data handling

## Setup

Clone the repo and install dependencies:

```bash
git clone https://github.com/yourusername/oee-universal-analyzer.git
cd oee-universal-analyzer
pip install -r requirements.txt
```

### Database

The app doesn't ship with a database or any data — you connect it to your own PostgreSQL instance. Create a `.streamlit/secrets.toml` file (there's a `secrets.toml.example` in the repo showing the format) with:

```toml
DB_URL = "postgresql+psycopg2://username:password@host:port/database_name"
```

This file is excluded from git via `.gitignore`, so credentials never get committed.

The app expects two tables, `machines` and `production_shifts` — see the schema below. If they don't exist yet, the app creates them automatically on first run, but you'll still need to load your own production data into them separately (this app only reads, it doesn't import data).

### Run it

```bash
streamlit run app.py
```

Opens at `http://localhost:8501`.

## Schema

**machines**

| column | type | notes |
|---|---|---|
| machine_id | varchar(20) | primary key |
| company | varchar(100) | |
| sector | varchar(50) | |
| country | varchar(50) | |
| floor | varchar(50) | |
| machine_type | varchar(100) | |
| ideal_cycle_time_sec | numeric | seconds per part at ideal speed |
| oee_target | numeric | target OEE % |

**production_shifts**

| column | type | notes |
|---|---|---|
| id | serial | primary key |
| machine_id | varchar(20) | references machines |
| date | date | |
| shift_name | varchar(20) | |
| operator | varchar(100) | |
| shift_hrs | numeric | total shift length |
| break_downtime_hrs | numeric | planned breaks |
| changeover_downtime_hrs | numeric | setup/changeover time |
| unplanned_downtime_hrs | numeric | breakdowns |
| total_parts_produced | integer | |
| scrap_parts | integer | |
| rework_parts | integer | |
| customer_demand | integer | used to calculate takt time |

## Project structure

```
oee-universal-analyzer/
├── app.py
├── requirements.txt
├── secrets.toml.example
├── .gitignore
├── LICENSE
└── README.md
```

## License

MIT — see LICENSE.
