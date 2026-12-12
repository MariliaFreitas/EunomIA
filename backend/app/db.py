import os

import sqlite3

from contextlib import contextmanager

from datetime import datetime, time, timedelta

from pathlib import Path


def database_path() -> Path:
    configured = os.getenv("DATABASE_PATH", "./eunomia.db")

    path = Path(configured)

    if not path.is_absolute():
        path = Path(__file__).resolve().parents[1] / path

    path.parent.mkdir(parents=True, exist_ok=True)

    return path


@contextmanager
def connect():
    connection = sqlite3.connect(database_path())

    connection.row_factory = sqlite3.Row

    connection.execute("PRAGMA foreign_keys = ON")

    try:
        yield connection
        connection.commit()
    finally:
        connection.close()


def initialize_database():
    with connect() as connection:
        is_new_database = (
            connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'events'"
            ).fetchone()
            is None
        )
        connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                id TEXT PRIMARY KEY,
                email TEXT NOT NULL UNIQUE,
                display_name TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS events (
                id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL REFERENCES users(id),
                provider_id TEXT,
                source_ref TEXT,
                title TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                starts_at TEXT NOT NULL,
                ends_at TEXT NOT NULL,
                location TEXT NOT NULL DEFAULT '',
                sender TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'confirmed',
                source TEXT NOT NULL DEFAULT 'manual',
                preparation TEXT NOT NULL DEFAULT '',
                pending_action TEXT,
                pending_payload TEXT,
                previous_status TEXT,
                updated_at TEXT NOT NULL,
                UNIQUE(user_id, provider_id),
                UNIQUE(user_id, source_ref)
            );

            CREATE TABLE IF NOT EXISTS tasks (
                id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL REFERENCES users(id),
                provider_id TEXT,
                event_id TEXT REFERENCES events(id) ON DELETE SET NULL,
                source_ref TEXT,
                title TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                sender TEXT NOT NULL DEFAULT '',
                responsible TEXT,
                due_at TEXT,
                deadline_reference TEXT,
                inferred_fields TEXT NOT NULL DEFAULT '[]',
                status TEXT NOT NULL DEFAULT 'pending',
                source TEXT NOT NULL DEFAULT 'manual',
                pending_action TEXT,
                pending_payload TEXT,
                previous_status TEXT,
                UNIQUE(user_id, source_ref)
            );

            CREATE TABLE IF NOT EXISTS emails (
                id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL REFERENCES users(id),
                provider_id TEXT UNIQUE,
                conversation_id TEXT NOT NULL,
                subject TEXT NOT NULL,
                sender TEXT NOT NULL DEFAULT '',
                received_at TEXT NOT NULL,
                snippet TEXT NOT NULL DEFAULT ''
            );

            CREATE TABLE IF NOT EXISTS email_events (
                email_id TEXT NOT NULL REFERENCES emails(id) ON DELETE CASCADE,
                event_id TEXT NOT NULL REFERENCES events(id) ON DELETE CASCADE,
                PRIMARY KEY(email_id, event_id)
            );

            CREATE TABLE IF NOT EXISTS decision_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL REFERENCES users(id),
                record_type TEXT NOT NULL,
                record_id TEXT NOT NULL,
                action TEXT NOT NULL,
                previous_status TEXT,
                new_status TEXT,
                details_json TEXT NOT NULL DEFAULT '{}',
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS integrations (
                name TEXT PRIMARY KEY,
                credentials_json TEXT NOT NULL,
                account_email TEXT NOT NULL DEFAULT ''
            );

            CREATE TABLE IF NOT EXISTS event_calendar_links (
                event_id TEXT NOT NULL REFERENCES events(id) ON DELETE CASCADE,
                account_email TEXT NOT NULL,
                provider_id TEXT NOT NULL,
                calendar_id TEXT NOT NULL DEFAULT 'primary',
                PRIMARY KEY(event_id, account_email)
            );

            CREATE TABLE IF NOT EXISTS oauth_states (
                state TEXT PRIMARY KEY,
                created_at TEXT NOT NULL,
                code_verifier TEXT
            );
            """
        )

        integration_columns = {
            row["name"] for row in connection.execute("PRAGMA table_info(integrations)")
        }
        connection.executescript("""
            CREATE TABLE IF NOT EXISTS email_scan_state (
                user_id TEXT NOT NULL REFERENCES users(id), thread_id TEXT NOT NULL,
                content_hash TEXT NOT NULL, records_json TEXT NOT NULL,
                PRIMARY KEY(user_id, thread_id)
            );
            CREATE TABLE IF NOT EXISTS email_scan_items (
                user_id TEXT NOT NULL REFERENCES users(id), fingerprint TEXT NOT NULL,
                PRIMARY KEY(user_id, fingerprint)
            );
        """)
        for column in ("account_name", "connection_id"):
            if column not in integration_columns:
                connection.execute(f"ALTER TABLE integrations ADD COLUMN {column} TEXT NOT NULL DEFAULT ''")

        oauth_columns = {
            row["name"]
            for row in connection.execute(
                "PRAGMA table_info(oauth_states)"
            ).fetchall()
        }

        if "code_verifier" not in oauth_columns:
            connection.execute(
                "ALTER TABLE oauth_states ADD COLUMN code_verifier TEXT"
            )

        task_columns = {
            row["name"]
            for row in connection.execute(
                "PRAGMA table_info(tasks)"
            ).fetchall()
        }

        if "source_ref" not in task_columns:
            connection.execute(
                "ALTER TABLE tasks ADD COLUMN source_ref TEXT"
            )

        if "provider_id" not in task_columns:
            connection.execute(
                "ALTER TABLE tasks ADD COLUMN provider_id TEXT"
            )

        if "responsible" not in task_columns:
            connection.execute(
                "ALTER TABLE tasks ADD COLUMN responsible TEXT"
            )

        if "description" not in task_columns:
            connection.execute(
                "ALTER TABLE tasks ADD COLUMN description TEXT NOT NULL DEFAULT ''"
            )

        if "deadline_reference" not in task_columns:
            connection.execute(
                "ALTER TABLE tasks ADD COLUMN deadline_reference TEXT"
            )
        if "inferred_fields" not in task_columns:
            connection.execute(
                "ALTER TABLE tasks ADD COLUMN inferred_fields TEXT NOT NULL DEFAULT '[]'"
            )
        if "sender" not in task_columns:
            connection.execute(
                "ALTER TABLE tasks ADD COLUMN sender TEXT NOT NULL DEFAULT ''"
            )
        for column in ("pending_action", "pending_payload", "previous_status"):
            if column not in task_columns:
                connection.execute(f"ALTER TABLE tasks ADD COLUMN {column} TEXT")

        event_columns = {
            row["name"]
            for row in connection.execute("PRAGMA table_info(events)").fetchall()
        }
        if "inferred_fields" not in event_columns:
            connection.execute(
                "ALTER TABLE events ADD COLUMN inferred_fields TEXT NOT NULL DEFAULT '[]'"
            )
        if "sender" not in event_columns:
            connection.execute(
                "ALTER TABLE events ADD COLUMN sender TEXT NOT NULL DEFAULT ''"
            )
        if "all_day" not in event_columns:
            connection.execute("ALTER TABLE events ADD COLUMN all_day INTEGER NOT NULL DEFAULT 0")
        for column, definition in {
            "participants_json": "TEXT NOT NULL DEFAULT '[]'",
            "provider_calendar_id": "TEXT NOT NULL DEFAULT 'primary'",
            "duplicate_candidates_json": "TEXT NOT NULL DEFAULT '[]'",
            "review_only": "INTEGER NOT NULL DEFAULT 0",
        }.items():
            if column not in event_columns:
                connection.execute(f"ALTER TABLE events ADD COLUMN {column} {definition}")
        for column in ("pending_action", "pending_payload", "previous_status"):
            if column not in event_columns:
                connection.execute(f"ALTER TABLE events ADD COLUMN {column} TEXT")
        if "inbox_email" not in event_columns:
            connection.execute("ALTER TABLE events ADD COLUMN inbox_email TEXT NOT NULL DEFAULT ''")

        # EV-02/03/05/07: convidados, conta de destino e origem rastreável do compromisso.
        for column, definition in {
            "timeline_json": "TEXT NOT NULL DEFAULT '[]'",
            "attendees_json": "TEXT NOT NULL DEFAULT '[]'",
            "participant_candidates_json": "TEXT NOT NULL DEFAULT '[]'",
            "calendar_account": "TEXT NOT NULL DEFAULT ''",
        }.items():
            if column not in event_columns:
                connection.execute(f"ALTER TABLE events ADD COLUMN {column} {definition}")

        task_columns = {
            row["name"] for row in connection.execute("PRAGMA table_info(tasks)")
        }
        if "inbox_email" not in task_columns:
            connection.execute("ALTER TABLE tasks ADD COLUMN inbox_email TEXT NOT NULL DEFAULT ''")
        if "timeline_json" not in task_columns:
            connection.execute("ALTER TABLE tasks ADD COLUMN timeline_json TEXT NOT NULL DEFAULT '[]'")
        if "provider_account" not in task_columns:
            # Conta Google em que a tarefa foi criada; vazio para tarefas anteriores, até a conta ser identificada.
            connection.execute("ALTER TABLE tasks ADD COLUMN provider_account TEXT NOT NULL DEFAULT ''")
        if "provider_link" not in task_columns:
            # '' = vínculo sem pendência; 'unverified' = tarefa antiga cuja conta Google ainda não foi identificada.
            connection.execute("ALTER TABLE tasks ADD COLUMN provider_link TEXT NOT NULL DEFAULT ''")
        connection.execute("CREATE TABLE IF NOT EXISTS user_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        for column, definition in {
            "snoozed_until": "TEXT",          # adiada até; o prazo não muda
            "estimate_minutes": "INTEGER",    # duração estimada para o planejamento
            "prep_offset_minutes": "INTEGER", # preparação de reunião: minutos antes do início
        }.items():
            if column not in task_columns:
                connection.execute(f"ALTER TABLE tasks ADD COLUMN {column} {definition}")
        if "snoozed_until" not in {row["name"] for row in connection.execute("PRAGMA table_info(events)")}:
            connection.execute("ALTER TABLE events ADD COLUMN snoozed_until TEXT")
        connection.execute("""CREATE TABLE IF NOT EXISTS delegations (
            id TEXT PRIMARY KEY, user_id TEXT NOT NULL, source_key TEXT NOT NULL UNIQUE, thread_id TEXT NOT NULL,
            mailbox TEXT NOT NULL DEFAULT '', title TEXT NOT NULL, assignee_name TEXT NOT NULL DEFAULT '',
            assignee_email TEXT NOT NULL DEFAULT '', requested_message_id TEXT NOT NULL, requested_at TEXT,
            due_at TEXT, status TEXT NOT NULL, last_update TEXT NOT NULL DEFAULT '', snoozed_until TEXT,
            updated_at TEXT NOT NULL, resolved_at TEXT)""")
        connection.execute("""CREATE TABLE IF NOT EXISTS reminders (
            id TEXT PRIMARY KEY, user_id TEXT NOT NULL, title TEXT NOT NULL, rule TEXT NOT NULL, at_time TEXT NOT NULL,
            weekday INTEGER, monthday INTEGER, start_date TEXT, next_at TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1,
            snoozed_until TEXT, last_done_at TEXT, created_at TEXT NOT NULL)""")
        # Última varredura concluída por conta, para a varredura incremental.
        connection.execute("""CREATE TABLE IF NOT EXISTS scan_cursors (
            account_email TEXT PRIMARY KEY, last_scan_at TEXT NOT NULL)""")
        # Anexos que o usuário pediu para analisar (imagens decorativas ou acima do limite por conversa).
        connection.execute("""CREATE TABLE IF NOT EXISTS attachment_requests (
            message_id TEXT NOT NULL, filename TEXT NOT NULL, requested_at TEXT NOT NULL,
            PRIMARY KEY (message_id, filename))""")

        email_columns = {
            row["name"] for row in connection.execute("PRAGMA table_info(emails)")
        }
        for column, definition in {
            "gmail_message_id": "TEXT NOT NULL DEFAULT ''",
            "gmail_thread_id": "TEXT NOT NULL DEFAULT ''",
            "mailbox": "TEXT NOT NULL DEFAULT ''",
            "recipients": "TEXT NOT NULL DEFAULT ''",
            "cc": "TEXT NOT NULL DEFAULT ''",
            "attachments_json": "TEXT NOT NULL DEFAULT '[]'",
            "links_json": "TEXT NOT NULL DEFAULT '[]'",
        }.items():
            if column not in email_columns:
                connection.execute(f"ALTER TABLE emails ADD COLUMN {column} {definition}")

        # EV-08: estado persistente do diálogo, isolado pelo conjunto de contas conectadas.
        connection.executescript("""
            CREATE TABLE IF NOT EXISTS chat_sessions (
                id TEXT PRIMARY KEY,
                scope TEXT NOT NULL,
                state_json TEXT NOT NULL DEFAULT '{}',
                summary TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS chat_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT NOT NULL REFERENCES chat_sessions(id) ON DELETE CASCADE,
                role TEXT NOT NULL,
                text TEXT NOT NULL,
                payload_json TEXT NOT NULL DEFAULT '{}',
                summarized INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            );
        """)

        connection.execute(
            """INSERT OR IGNORE INTO event_calendar_links(event_id, account_email, provider_id, calendar_id)
               SELECT events.id, integrations.account_email, events.provider_id,
                      COALESCE(events.provider_calendar_id, 'primary')
               FROM events JOIN integrations ON integrations.name='google'
               WHERE events.provider_id IS NOT NULL"""
        )

        connection.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS
            idx_tasks_source_ref
            ON tasks(user_id, source_ref)
            """
        )

        connection.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS
            idx_tasks_provider_id
            ON tasks(user_id, provider_id)
            """
        )

        connection.execute(
            """
            INSERT OR IGNORE INTO users(
                id,
                email,
                display_name
            )
            VALUES (?, ?, ?)
            """,
            (
                "demo",
                "demo@eunomia.app",
                "Diego",
            ),
        )

        if is_new_database and connection.execute(
            "SELECT COUNT(*) FROM events"
        ).fetchone()[0] == 0:
            _seed_demo_data(connection)


def _seed_demo_data(connection: sqlite3.Connection):
    from uuid import uuid4

    now = datetime.now().astimezone()

    today = now.date()

    event_id = str(uuid4())

    start = datetime.combine(
        today,
        time(15, 0),
        tzinfo=now.tzinfo,
    )

    if start <= now:
        start = datetime.combine(
            today + timedelta(days=1),
            time(15, 0),
            tzinfo=now.tzinfo,
        )

    end = start + timedelta(hours=1)

    connection.execute(
        """
        INSERT INTO events(
            id,
            user_id,
            source_ref,
            title,
            description,
            starts_at,
            ends_at,
            location,
            status,
            source,
            preparation,
            updated_at
        )
        VALUES (
            ?,
            'demo',
            'demo-thread-reuniao-pedro',
            ?,
            ?,
            ?,
            ?,
            ?,
            'detected',
            'email',
            ?,
            ?
        )
        """,
        (
            event_id,
            "Reunião de planejamento com Pedro",
            (
                "Conversa consolidada: sugestão inicial, "
                "confirmação do horário e link da reunião."
            ),
            start.isoformat(),
            end.isoformat(),
            "Google Meet",
            "Revisar a apresentação antes do encontro.",
            now.isoformat(),
        ),
    )

    confirmed_start = start + timedelta(days=1)

    connection.execute(
        """
        INSERT INTO events(
            id,
            user_id,
            title,
            description,
            starts_at,
            ends_at,
            location,
            status,
            source,
            updated_at
        )
        VALUES (
            ?,
            'demo',
            ?,
            ?,
            ?,
            ?,
            ?,
            'confirmed',
            'calendar',
            ?
        )
        """,
        (
            str(uuid4()),
            "Revisão do projeto EunomIA",
            "Revisão semanal do protótipo.",
            confirmed_start.isoformat(),
            (
                confirmed_start
                + timedelta(hours=1)
            ).isoformat(),
            "Sala 2",
            now.isoformat(),
        ),
    )

    connection.execute(
        """
        INSERT INTO tasks(
            id,
            user_id,
            event_id,
            title,
            due_at,
            status,
            source
        )
        VALUES (
            ?,
            'demo',
            ?,
            ?,
            ?,
            'pending',
            'email'
        )
        """,
        (
            str(uuid4()),
            event_id,
            "Revisar a apresentação para a reunião",
            (
                start
                - timedelta(hours=2)
            ).isoformat(),
        ),
    )

    first_email = str(uuid4())
    second_email = str(uuid4())

    for (
        email_id,
        subject,
        sender,
        snippet,
        received_at,
    ) in (
        (
            first_email,
            "Reunião de planejamento",
            "pedro@exemplo.com",
            "Podemos conversar esta semana sobre o planejamento?",
            (
                now
                - timedelta(days=2)
            ).isoformat(),
        ),
        (
            second_email,
            "Re: Reunião de planejamento",
            "pedro@exemplo.com",
            (
                "Confirmado para o horário combinado. "
                "Segue o link; por favor, revise a apresentação."
            ),
            (
                now
                - timedelta(days=1)
            ).isoformat(),
        ),
    ):
        connection.execute(
            """
            INSERT INTO emails(
                id,
                user_id,
                conversation_id,
                subject,
                sender,
                received_at,
                snippet
            )
            VALUES (
                ?,
                'demo',
                'demo-thread-reuniao-pedro',
                ?,
                ?,
                ?,
                ?
            )
            """,
            (
                email_id,
                subject,
                sender,
                received_at,
                snippet,
            ),
        )

        connection.execute(
            """
            INSERT INTO email_events(
                email_id,
                event_id
            )
            VALUES (?, ?)
            """,
            (
                email_id,
                event_id,
            ),
        )
