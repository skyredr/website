import os
import re
import runpy
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch


_test_database_dir = tempfile.TemporaryDirectory()
_original_database_setting = os.environ.get("CLUB_DATABASE")
os.environ["CLUB_DATABASE"] = str(Path(_test_database_dir.name) / "bootstrap.db")

import app as site

if _original_database_setting is None:
    os.environ.pop("CLUB_DATABASE", None)
else:
    os.environ["CLUB_DATABASE"] = _original_database_setting


class ClubAppTests(unittest.TestCase):
    def setUp(self):
        self.database_dir = tempfile.TemporaryDirectory()
        self.original_database = site.DATABASE
        site.DATABASE = Path(self.database_dir.name) / "club.db"
        site.initialize_database()
        site.app.config["TESTING"] = True
        self.client = site.app.test_client()

    def tearDown(self):
        site.DATABASE = self.original_database
        self.database_dir.cleanup()

    def run_vercel_entrypoint(self, database_path, secret_key, script=None):
        environment = os.environ.copy()
        environment.update(
            {
                "VERCEL": "1",
                "DATABASE_URL": "",
                "CLUB_DATABASE": str(database_path),
            }
        )
        if secret_key is None:
            environment["SECRET_KEY"] = ""
        else:
            environment["SECRET_KEY"] = secret_key

        entrypoint = Path(__file__).resolve().parents[1] / "api" / "index.py"
        command = script or "import runpy; runpy.run_path({!r})".format(str(entrypoint))
        return subprocess.run(
            [sys.executable, "-c", command],
            capture_output=True,
            cwd=tempfile.gettempdir(),
            env=environment,
            text=True,
        )

    def test_vercel_import_defers_database_initialization_until_database_use(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            database_path = Path(temporary_directory) / "club.db"
            entrypoint = Path(__file__).resolve().parents[1] / "api" / "index.py"
            command = (
                "import runpy; from pathlib import Path; "
                "app = runpy.run_path({entrypoint!r})['app']; "
                "database = Path({database!r}); "
                "assert Path(app.static_folder) == Path({static!r}); "
                "assert Path(app.template_folder) == Path({templates!r}); "
                "assert not database.exists(); "
                "client = app.test_client(); "
                "assert client.get('/healthz').status_code == 200; "
                "assert database.exists(); "
                "events = client.get('/api/events'); "
                "assert events.status_code == 200; "
                "assert len(events.json) == 3"
            ).format(
                entrypoint=str(entrypoint),
                database=str(database_path),
                static=str(entrypoint.parents[1] / "static"),
                templates=str(entrypoint.parents[1] / "templates"),
            )
            environment = os.environ.copy()
            environment.update(
                {
                    "VERCEL": "1",
                    "SECRET_KEY": "test-secret",
                    "DATABASE_URL": "",
                    "CLUB_DATABASE": str(database_path),
                }
            )

            result = subprocess.run(
                [sys.executable, "-c", command],
                capture_output=True,
                cwd=tempfile.gettempdir(),
                env=environment,
                text=True,
            )

            self.assertEqual(result.returncode, 0, result.stderr)

    def test_vercel_import_uses_ephemeral_secret_when_secret_is_missing_or_blank(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            database_path = Path(temporary_directory) / "club.db"
            entrypoint = Path(__file__).resolve().parents[1] / "api" / "index.py"
            command = (
                "import runpy; "
                "app = runpy.run_path({!r})['app']; "
                "assert len(app.config['SECRET_KEY']) == 32"
            ).format(str(entrypoint))

            for secret_key in (None, "  "):
                with self.subTest(secret_key=secret_key):
                    result = self.run_vercel_entrypoint(
                        database_path,
                        secret_key,
                        script=command,
                    )

                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertIn(
                        "SECRET_KEY is missing; using an ephemeral key",
                        result.stderr,
                    )
                    self.assertFalse(database_path.exists())

    def test_vercel_import_prefers_configured_secret_key(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            database_path = Path(temporary_directory) / "club.db"
            entrypoint = Path(__file__).resolve().parents[1] / "api" / "index.py"
            command = (
                "import runpy; "
                "app = runpy.run_path({!r})['app']; "
                "assert app.config['SECRET_KEY'] == 'configured-secret'"
            ).format(str(entrypoint))
            environment = os.environ.copy()
            environment.update(
                {
                    "VERCEL": "1",
                    "SECRET_KEY": "configured-secret",
                    "DATABASE_URL": "",
                    "CLUB_DATABASE": str(database_path),
                }
            )

            result = subprocess.run(
                [sys.executable, "-c", command],
                capture_output=True,
                cwd=tempfile.gettempdir(),
                env=environment,
                text=True,
            )

            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertNotIn("SECRET_KEY is missing", result.stderr)
            self.assertFalse(database_path.exists())

    def test_vercel_rewrite_paths_reach_root_and_api_routes(self):
        entrypoint = Path(__file__).resolve().parents[1] / "api" / "index.py"
        runpy.run_path(str(entrypoint))

        rewritten_api = self.client.get(
            "/api/index?__vercel_original_path=%2Fapi%2Fevents"
        )
        self.assertEqual(rewritten_api.status_code, 200)
        self.assertEqual(len(rewritten_api.json), len(site.EVENTS))

        prefixed_api = self.client.get("/api/index/api/events")
        self.assertEqual(prefixed_api.status_code, 200)
        self.assertEqual(len(prefixed_api.json), len(site.EVENTS))

        trailing_api = self.client.get("/api/events/")
        self.assertEqual(trailing_api.status_code, 200)
        self.assertEqual(len(trailing_api.json), len(site.EVENTS))
        self.assertEqual(self.client.get("/account/login/").status_code, 200)
        health = self.client.get("/healthz/")
        self.assertEqual(health.status_code, 200)
        self.assertIn("deployment_commit", health.json)
        self.assertIn("wsgi_wrapper", health.json)

        rewritten_static = self.client.get(
            "/api/index?__vercel_original_path=%2Fstatic%2Fstyles.css"
        )
        self.assertEqual(rewritten_static.status_code, 200)
        self.assertIn(b"#f1f2f5", rewritten_static.data)
        rewritten_static.close()

        rewritten_favicon = self.client.get(
            "/api/index?__vercel_original_path=%2Ffavicon.ico",
            follow_redirects=True,
        )
        self.assertEqual(rewritten_favicon.status_code, 200)
        self.assertEqual(rewritten_favicon.mimetype, "image/svg+xml")
        rewritten_favicon.close()

        with patch.object(Path, "is_file", return_value=False):
            missing_favicon = self.client.get(
                "/api/index?__vercel_original_path=%2Ffavicon.ico"
            )
        self.assertEqual(missing_favicon.status_code, 204)

        api_with_original_path_query = self.client.get(
            "/api/events?__vercel_original_path=%2F"
        )
        self.assertEqual(api_with_original_path_query.status_code, 200)
        self.assertEqual(len(api_with_original_path_query.json), len(site.EVENTS))

        for favicon_path in ("/favicon.ico", "/favicon.png", "/favicon.svg"):
            with self.subTest(favicon_path=favicon_path):
                favicon = self.client.get(favicon_path, follow_redirects=True)
                self.assertEqual(favicon.status_code, 200)
                self.assertEqual(favicon.mimetype, "image/svg+xml")
                favicon.close()

        self.assertEqual(
            self.client.get("/api/index", follow_redirects=True).status_code,
            200,
        )

        rewritten_root = self.client.get(
            "/api/index?__vercel_original_path=%2F",
            follow_redirects=True,
            environ_overrides={"SCRIPT_NAME": "/deployment-prefix"},
        )
        self.assertEqual(rewritten_root.status_code, 200)
        self.assertIn(b"SIGN IN", rewritten_root.data)

        query_path_favicon = self.client.get(
            "/api/index?path=favicon.ico",
            follow_redirects=True,
        )
        self.assertEqual(query_path_favicon.status_code, 200)
        self.assertEqual(query_path_favicon.mimetype, "image/svg+xml")
        query_path_favicon.close()

        matched_path_favicon = self.client.get(
            "/api/index",
            headers={"X-Matched-Path": "/favicon.ico"},
            follow_redirects=True,
        )
        self.assertEqual(matched_path_favicon.status_code, 200)
        self.assertEqual(matched_path_favicon.mimetype, "image/svg+xml")
        matched_path_favicon.close()

    def test_every_flask_route_matches_with_a_trailing_slash(self):
        adapter = site.app.url_map.bind("example.test")
        for rule in site.app.url_map.iter_rules():
            values = {name: "route-test" for name in rule.arguments}
            _, path = rule.build(values)
            if path != "/":
                path = path.rstrip("/") + "/"

            for method in rule.methods - {"HEAD", "OPTIONS"}:
                with self.subTest(path=path, method=method):
                    endpoint, _ = adapter.match(path, method=method)
                    self.assertEqual(endpoint, rule.endpoint)

    def test_marketplace_starts_empty_and_links_to_member_listing(self):
        marketplace = self.client.get("/marketplace")
        self.assertEqual(marketplace.status_code, 200)
        self.assertIn(b"Your CPM 2 build.", marketplace.data)
        self.assertIn(b"No builds listed yet.", marketplace.data)
        self.assertIn(b"NO SAMPLE INVENTORY", marketplace.data)
        self.assertNotIn(b"Honda Civic Type R", marketplace.data)
        self.assertNotIn(b"Sample listings", marketplace.data)
        self.assertIn(b"/static/marketplace.js", marketplace.data)
        self.assertNotIn(b"data-search=", marketplace.data)
        self.assertIn(b'href="/account/login">SIGN IN TO LIST A BUILD', marketplace.data)

        homepage = self.client.get("/club")
        self.assertIn(
            b'href="/marketplace">VIEW CPM 2 MARKETPLACE',
            homepage.data,
        )
        for path in ("/", "/marketplace", "/events", "/membership"):
            self.assertIn(
                f'href="{path}"'.encode(),
                marketplace.data,
            )

        events = self.client.get("/events")
        self.assertEqual(events.status_code, 302)
        self.assertEqual(events.headers["Location"], "/club#events")
        membership = self.client.get("/membership")
        self.assertEqual(membership.status_code, 302)
        self.assertEqual(membership.headers["Location"], "/club#join")

    def test_marketplace_posting_requires_a_signed_in_member(self):
        response = self.client.post("/marketplace/listings")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers["Location"], "/account/login")

    def test_member_can_publish_cpm2_listing_with_explicit_public_email_consent(self):
        self.signup(email="driver@example.com")
        self.login(email="driver@example.com")
        csrf = self.csrf_token("/marketplace")

        response = self.client.post(
            "/marketplace/listings",
            data={
                "csrf_token": csrf,
                "title": "Skyline GT-R street build",
                "description": "RWD swap, tuned suspension, clean condition.",
                "country": "Philippines",
                "currency": "PHP",
                "price_amount": "12500.50",
                "contact_email": "driver@example.com",
                "publish_email": "on",
            },
            follow_redirects=True,
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Your CPM 2 car listing is live.", response.data)
        self.assertIn(b"Skyline GT-R street build", response.data)
        self.assertIn(b"PHP", response.data)
        self.assertIn(b"12,500.50", response.data)
        self.assertIn(b"mailto:driver@example.com", response.data)
        with site.get_db() as connection:
            listing = connection.execute(
                """
                SELECT gamer_tag, country, currency, price_amount, contact_email
                FROM marketplace_listings
                """
            ).fetchone()
        self.assertEqual(listing["gamer_tag"], "smoke.driver")
        self.assertEqual(listing["country"], "Philippines")
        self.assertEqual(listing["currency"], "PHP")
        self.assertEqual(listing["price_amount"], "12500.50")
        self.assertEqual(listing["contact_email"], "driver@example.com")

    def test_marketplace_does_not_publish_contact_email_without_consent(self):
        self.signup(email="driver@example.com")
        self.login(email="driver@example.com")
        csrf = self.csrf_token("/marketplace")

        response = self.client.post(
            "/marketplace/listings",
            data={
                "csrf_token": csrf,
                "title": "Skyline GT-R street build",
                "description": "Street build with upgraded suspension.",
                "country": "Philippines",
                "currency": "PHP",
                "price_amount": "12500",
                "contact_email": "driver@example.com",
            },
            follow_redirects=True,
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Check the car name, description", response.data)
        self.assertNotIn(b"Skyline GT-R street build", response.data)
        with site.get_db() as connection:
            count = connection.execute(
                "SELECT COUNT(*) AS count FROM marketplace_listings"
            ).fetchone()["count"]
        self.assertEqual(count, 0)

    def test_marketplace_rejects_nonpositive_or_malformed_prices(self):
        self.signup(email="driver@example.com")
        self.login(email="driver@example.com")
        csrf = self.csrf_token("/marketplace")

        for price in ("0", "-10", "1e3"):
            with self.subTest(price=price):
                response = self.client.post(
                    "/marketplace/listings",
                    data={
                        "csrf_token": csrf,
                        "title": "Skyline GT-R street build",
                        "description": "Street build with upgraded suspension.",
                        "country": "Philippines",
                        "currency": "PHP",
                        "price_amount": price,
                        "contact_email": "driver@example.com",
                        "publish_email": "on",
                    },
                    follow_redirects=True,
                )
                self.assertEqual(response.status_code, 200)
                self.assertIn(b"Check the car name, description", response.data)

        with site.get_db() as connection:
            count = connection.execute(
                "SELECT COUNT(*) AS count FROM marketplace_listings"
            ).fetchone()["count"]
        self.assertEqual(count, 0)

    def test_template_endpoints_and_static_assets_exist(self):
        template_directory = site.BASE_DIR / "templates"
        for template_path in template_directory.glob("*.html"):
            template = template_path.read_text(encoding="utf-8")
            endpoints = re.findall(r"url_for\(['\"]([^'\"]+)", template)
            assets = re.findall(
                r"url_for\(['\"]static['\"],\s*filename=['\"]([^'\"]+)",
                template,
            )
            fragments = re.findall(r"href=['\"]#([^'\"]*)", template)
            element_ids = set(
                re.findall(r"\bid=['\"]([^'\"]+)", template)
            )

            for endpoint in endpoints:
                with self.subTest(template=template_path.name, endpoint=endpoint):
                    self.assertIn(endpoint, site.app.view_functions)
            for asset in assets:
                with self.subTest(template=template_path.name, asset=asset):
                    self.assertTrue((site.BASE_DIR / "static" / asset).is_file())
            for fragment in fragments:
                if fragment:
                    with self.subTest(template=template_path.name, fragment=fragment):
                        self.assertIn(fragment, element_ids)

    def test_vercel_404_logs_incoming_and_restored_paths(self):
        entrypoint = Path(__file__).resolve().parents[1] / "api" / "index.py"
        runpy.run_path(str(entrypoint))

        with self.assertLogs(site.app.logger, level="WARNING") as captured:
            response = self.client.get(
                "/api/index?__vercel_original_path=%2Fnot-a-route&probe=1"
            )

        self.assertEqual(response.status_code, 404)
        log_output = "\n".join(captured.output)
        self.assertIn("original_PATH_INFO='/api/index'", log_output)
        self.assertIn(
            "original_QUERY_STRING='__vercel_original_path=%2Fnot-a-route&probe=1'",
            log_output,
        )
        self.assertIn("PATH_INFO='/not-a-route'", log_output)
        self.assertIn("QUERY_STRING='probe=1'", log_output)
        self.assertIn("matched_route=None", log_output)

    def test_vercel_sqlite_default_uses_tmp_without_import_initialization(self):
        entrypoint = Path(__file__).resolve().parents[1] / "api" / "index.py"
        command = (
            "import runpy, sys; from pathlib import Path; "
            "runpy.run_path({!r}); "
            "app = sys.modules['app']; "
            "assert app.DATABASE == Path('/tmp/club.db'); "
            "assert app._initialized_database is None"
        ).format(str(entrypoint))
        environment = os.environ.copy()
        environment.update(
            {
                "VERCEL": "1",
                "SECRET_KEY": "test-secret",
                "DATABASE_URL": "",
                "CLUB_DATABASE": "",
            }
        )

        result = subprocess.run(
            [sys.executable, "-c", command],
            capture_output=True,
            cwd=tempfile.gettempdir(),
            env=environment,
            text=True,
        )

        self.assertEqual(result.returncode, 0, result.stderr)

    def test_vercel_sqlite_override_never_writes_inside_the_repository(self):
        entrypoint = Path(__file__).resolve().parents[1] / "api" / "index.py"
        repository_database = Path(__file__).resolve().parents[1] / "vercel-read-only.db"
        command = (
            "import runpy, sys; from pathlib import Path; "
            "runpy.run_path({!r}); "
            "app = sys.modules['app']; "
            "assert app.DATABASE == Path({!r}) / 'club.db'; "
            "assert not Path({!r}).exists()"
        ).format(
            str(entrypoint),
            os.environ.get("TEMP") or os.environ.get("TMP"),
            str(repository_database),
        )
        environment = os.environ.copy()
        environment.update(
            {
                "VERCEL": "1",
                "SECRET_KEY": "test-secret",
                "DATABASE_URL": "",
                "CLUB_DATABASE": str(repository_database),
            }
        )
        result = subprocess.run(
            [sys.executable, "-c", command],
            capture_output=True,
            cwd=tempfile.gettempdir(),
            env=environment,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def csrf_token(self, path):
        response = self.client.get(path)
        self.assertEqual(response.status_code, 200)
        match = re.search(rb'name="csrf_token" value="([^"]+)"', response.data)
        self.assertIsNotNone(match)
        return match.group(1).decode()

    def signup(self, email="driver@example.com", gamer_tag="smoke.driver"):
        token = self.csrf_token("/account/signup")
        data = {
            "csrf_token": token,
            "email": email,
            "gamer_tag": gamer_tag,
            "go_to_ride": "Nissan Silvia S15",
            "password": "a-strong-password-123",
            "confirm_password": "a-strong-password-123",
        }
        if email.casefold() == site.FOUNDER_EMAIL:
            data["founder_setup_token"] = "test-founder-setup-token"
        with patch.object(site, "send_signup_email") as send_signup_email:
            with patch.object(
                site,
                "FOUNDER_SETUP_TOKEN",
                "test-founder-setup-token",
            ):
                response = self.client.post("/account/signup", data=data)
        self.assertEqual(response.status_code, 302)
        send_signup_email.assert_called_once_with(
            email.lower(), gamer_tag, "Nissan Silvia S15"
        )
        return None

    def login(self, email="driver@example.com"):
        token = self.csrf_token("/account/login")
        response = self.client.post(
            "/account/login",
            data={
                "csrf_token": token,
                "email": email,
                "password": "a-strong-password-123",
            },
        )
        self.assertEqual(response.status_code, 302)

    def application_payload(self, **overrides):
        with self.client.session_transaction() as browser_session:
            csrf_token = browser_session["csrf_token"]
        payload = {
            "applicant_name": "Sample Applicant",
            "applicant_email": "driver@example.com",
            "gamer_tag": "smoke.driver",
            "go_to_ride": "Nissan Silvia S15",
            "age": 19,
            "active_player_agreed": "true",
            "respectful_conduct_agreed": "true",
            "teamwork_agreed": "true",
            "in_game_name": "MSS • smoke.driver",
            "gc_nickname": "smoke.driver",
            "favorite_activity": "Cruises",
            "play_schedule": "Weekends",
            "notes": "I enjoy driving with the crew.",
            "group_chat_agreed": "true",
            "main_account_confirmed": "true",
            "facebook_profile_url": "https://www.facebook.com/smoke.driver",
            "contact_number": "+1 555 123 4567",
            "id_type": "School ID",
            "id_agreed": "true",
            "final_reminder_agreed": "true",
        }
        payload.update(overrides)
        return payload, {"X-CSRF-Token": csrf_token}

    def test_health_static_assets_and_public_event_view(self):
        health = self.client.get("/healthz")
        self.assertEqual(health.status_code, 200)
        self.assertEqual(health.json["status"], "ok")
        self.assertIn("deployment_commit", health.json)
        self.assertIn("wsgi_wrapper", health.json)
        static_response = self.client.get("/static/styles.css")
        self.assertEqual(static_response.status_code, 200)
        self.assertIn(b"#f1f2f5", static_response.data)
        static_response.close()

        signup_page = self.client.get("/account/signup")
        self.assertEqual(signup_page.status_code, 200)
        self.assertIn(b"JOIN THE<br><span>CREW.</span>", signup_page.data)
        self.assertIn(b'data-api-url="/api/signup"', signup_page.data)
        self.assertIn(b"Your password is securely hashed", signup_page.data)

        response = self.client.get("/club")
        self.assertEqual(response.status_code, 200)
        root_response = self.client.get("/")
        self.assertEqual(root_response.status_code, 200)
        self.assertIn(b"Midnight Suki Society", root_response.data)
        self.assertIn(b"Midnight Mountain Run", response.data)
        self.assertIn(b"SIGN IN", response.data)
        self.assertIn(b"05</span> / CLUB APPLICATION", response.data)
        self.assertIn(b"MSS \xe2\x80\xa2 Your Name", response.data)
        self.assertIn(b"Official Club", response.data)
        self.assertIn(
            b'04</span> / PULL UP <span>05</span> / CLUB APPLICATION',
            response.data,
        )
        self.assertEqual(response.data.count(b'class="account-gate'), 1)
        self.assertNotIn(b"data-event-add", response.data)
        self.assertNotIn(b"data-event-edit", response.data)
        events = self.client.get("/api/events")
        self.assertEqual(events.status_code, 200)
        self.assertEqual(
            [event["category"] for event in events.json],
            ["CRUISE", "CAR MEET", "DRIVE"],
        )

        rsvp = self.client.post("/rsvp", data={"event_id": "night-cruise"})
        self.assertEqual(rsvp.status_code, 302)
        self.assertEqual(rsvp.headers["Location"], "/account/login")

    def test_api_signup_signin_and_logout_use_hashed_users_and_session_identity(self):
        token = self.csrf_token("/account/signup")
        headers = {"X-CSRF-Token": token}
        payload = {
            "email": "New.Driver@Example.com",
            "gamer_tag": "new.driver",
            "go_to_ride": "Nissan Silvia S15",
            "password": "a-strong-password-123",
            "confirm_password": "a-strong-password-123",
        }
        with patch.object(site, "send_signup_email") as send_signup_email:
            created = self.client.post("/api/signup", json=payload, headers=headers)
        self.assertEqual(created.status_code, 201)
        self.assertTrue(created.json["email_sent"])
        send_signup_email.assert_called_once_with(
            "new.driver@example.com",
            "new.driver",
            "Nissan Silvia S15",
        )

        with site.get_db() as connection:
            user = connection.execute(
                """
                SELECT user_email, gamer_tag, go_to_ride, password_hash
                FROM users
                WHERE user_email = ?
                """,
                ("new.driver@example.com",),
            ).fetchone()
        self.assertEqual(user["gamer_tag"], "new.driver")
        self.assertEqual(user["go_to_ride"], "Nissan Silvia S15")
        self.assertNotEqual(user["password_hash"], payload["password"])
        self.assertTrue(
            site.check_password_hash(user["password_hash"], payload["password"])
        )

        duplicate = self.client.post("/api/signup", json=payload, headers=headers)
        self.assertEqual(duplicate.status_code, 409)

        login = self.client.post(
            "/api/signin",
            json={"email": "NEW.DRIVER@example.com", "password": payload["password"]},
            headers=headers,
        )
        self.assertEqual(login.status_code, 200)
        self.assertEqual(login.json["redirect_url"], "/club")
        with self.client.session_transaction() as browser_session:
            self.assertEqual(browser_session["user_email"], "new.driver@example.com")
            self.assertEqual(browser_session["gamer_tag"], "new.driver")
            self.assertEqual(browser_session["go_to_ride"], "Nissan Silvia S15")
            self.assertFalse(browser_session["is_founder"])
            logout_token = browser_session["csrf_token"]

        logout = self.client.post(
            "/api/logout",
            headers={"X-CSRF-Token": logout_token},
        )
        self.assertEqual(logout.status_code, 200)
        with self.client.session_transaction() as browser_session:
            self.assertNotIn("user_email", browser_session)

    def test_password_reset_requests_do_not_reveal_account_existence(self):
        login_page = self.client.get("/account/login")
        self.assertIn(
            b'href="/account/password-reset">Forgot your password?</a>',
            login_page.data,
        )
        self.signup(email="driver@example.com")
        csrf = self.csrf_token("/account/password-reset")
        request_data = {
            "csrf_token": csrf,
            "action": "request",
            "email": "driver@example.com",
        }

        with patch.object(site, "send_password_reset_email") as send_reset:
            existing = self.client.post(
                "/account/password-reset",
                data=request_data,
                follow_redirects=True,
            )
            missing = self.client.post(
                "/account/password-reset",
                data={**request_data, "email": "missing@example.com"},
                follow_redirects=True,
            )

        self.assertEqual(existing.status_code, 200)
        self.assertEqual(missing.status_code, 200)
        self.assertIn(
            b"If an account exists for that email, a password reset code will be sent.",
            existing.data,
        )
        self.assertIn(
            b"If an account exists for that email, a password reset code will be sent.",
            missing.data,
        )
        send_reset.assert_called_once()
        self.assertEqual(
            send_reset.call_args.args[0],
            "driver@example.com",
        )

        reset_code = send_reset.call_args.args[1]
        with site.get_db() as connection:
            reset = connection.execute(
                """
                SELECT password_reset_token_hash, password_reset_expires_at
                FROM users
                WHERE user_email = ?
                """,
                ("driver@example.com",),
            ).fetchone()
        self.assertNotEqual(
            reset["password_reset_token_hash"],
            reset_code,
        )
        self.assertTrue(
            site.secrets.compare_digest(
                reset["password_reset_token_hash"],
                site.hashlib.sha256(reset_code.encode("utf-8")).hexdigest(),
            )
        )
        self.assertIsNotNone(reset["password_reset_expires_at"])

    def test_password_reset_changes_password_and_revokes_existing_sessions(self):
        self.signup(email="driver@example.com")
        self.login(email="driver@example.com")

        other_client = site.app.test_client()
        login_page = other_client.get("/account/login")
        other_csrf = re.search(
            rb'name="csrf_token" value="([^"]+)"',
            login_page.data,
        ).group(1).decode()
        other_login = other_client.post(
            "/account/login",
            data={
                "csrf_token": other_csrf,
                "email": "driver@example.com",
                "password": "a-strong-password-123",
            },
        )
        self.assertEqual(other_login.status_code, 302)
        with other_client.session_transaction() as old_session:
            old_api_csrf = old_session["csrf_token"]

        reset_csrf = self.csrf_token("/account/password-reset")
        with patch.object(site, "send_password_reset_email") as send_reset:
            requested = self.client.post(
                "/account/password-reset",
                data={
                    "csrf_token": reset_csrf,
                    "action": "request",
                    "email": "driver@example.com",
                },
            )
        self.assertEqual(requested.status_code, 302)
        reset_code = send_reset.call_args.args[1]

        invalid_code = self.client.post(
            "/account/password-reset",
            data={
                "csrf_token": reset_csrf,
                "action": "reset",
                "email": "driver@example.com",
                "reset_code": "incorrect-reset-code",
                "new_password": "a-new-strong-password-456",
                "confirm_password": "a-new-strong-password-456",
            },
        )
        self.assertEqual(invalid_code.status_code, 302)

        completed = self.client.post(
            "/account/password-reset",
            data={
                "csrf_token": reset_csrf,
                "action": "reset",
                "email": "driver@example.com",
                "reset_code": reset_code,
                "new_password": "a-new-strong-password-456",
                "confirm_password": "a-new-strong-password-456",
            },
        )
        self.assertEqual(completed.status_code, 302)
        self.assertEqual(completed.headers["Location"], "/account/login")
        with self.client.session_transaction() as browser_session:
            self.assertNotIn("member_account_id", browser_session)

        expired_session = other_client.post(
            "/api/apply",
            json={},
            headers={"X-CSRF-Token": old_api_csrf},
        )
        self.assertEqual(expired_session.status_code, 401)

        login_csrf = self.csrf_token("/account/login")
        old_password = self.client.post(
            "/api/signin",
            json={
                "email": "driver@example.com",
                "password": "a-strong-password-123",
            },
            headers={"X-CSRF-Token": login_csrf},
        )
        self.assertEqual(old_password.status_code, 401)
        new_password = self.client.post(
            "/api/signin",
            json={
                "email": "driver@example.com",
                "password": "a-new-strong-password-456",
            },
            headers={"X-CSRF-Token": login_csrf},
        )
        self.assertEqual(new_password.status_code, 200)

    def test_api_signup_rejects_bad_email_short_password_and_mismatch(self):
        token = self.csrf_token("/account/signup")
        headers = {"X-CSRF-Token": token}
        valid_payload = {
            "email": "driver@example.com",
            "gamer_tag": "smoke.driver",
            "go_to_ride": "Nissan Silvia S15",
            "password": "a-strong-password-123",
            "confirm_password": "a-strong-password-123",
        }
        invalid_payloads = (
            {"email": "not-an-email"},
            {"password": "too-short"},
            {"confirm_password": "a-different-password"},
        )
        for override in invalid_payloads:
            with self.subTest(override=override):
                payload = {**valid_payload, **override}
                response = self.client.post("/api/signup", json=payload, headers=headers)
                self.assertEqual(response.status_code, 400)
                self.assertIn("error", response.json)
        with site.get_db() as connection:
            self.assertEqual(
                connection.execute("SELECT COUNT(*) FROM users").fetchone()[0],
                0,
            )

    def test_signup_notification_never_contains_password(self):
        with patch.object(site, "send_gmail_message") as send_gmail_message:
            site.send_signup_email(
                "driver@example.com",
                "smoke.driver",
                "Nissan Silvia S15",
            )
        message = send_gmail_message.call_args.args[0]
        self.assertIn("Go-to ride: Nissan Silvia S15", message.get_content())
        self.assertNotIn("password", message.get_content().casefold())

    def test_database_initialization_is_safe_across_concurrent_workers(self):
        with ThreadPoolExecutor(max_workers=4) as executor:
            list(executor.map(lambda _: site.initialize_database(), range(4)))
        with site.get_db() as connection:
            event_count = connection.execute(
                "SELECT COUNT(*) FROM events"
            ).fetchone()[0]
        self.assertEqual(event_count, len(site.EVENTS))

    def test_database_uses_canonical_tables_and_seeds_only_when_events_are_empty(self):
        with site.get_db() as connection:
            table_names = {
                row["name"]
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                )
            }
            self.assertTrue(
                {"users", "events", "rsvps", "applications"}.issubset(table_names)
            )
            connection.execute("DELETE FROM events")

        site.initialize_database()
        with site.get_db() as connection:
            events = connection.execute(
                "SELECT id, date, title, location, tag FROM events ORDER BY sort_order"
            ).fetchall()
        self.assertEqual(len(events), len(site.EVENTS))
        self.assertEqual(
            [row["title"] for row in events],
            [event["title"] for event in site.EVENTS],
        )

    def test_postgres_adapter_translates_sqlite_placeholders(self):
        self.assertEqual(
            site.PostgresConnection._adapt_query(
                "SELECT * FROM users WHERE id = ? AND user_email = ?"
            ),
            "SELECT * FROM users WHERE id = %s AND user_email = %s",
        )

    def test_existing_founder_account_is_unverified_on_upgrade(self):
        test_database = site.DATABASE
        legacy_database = Path(self.database_dir.name) / "legacy_founder.db"
        connection = sqlite3.connect(legacy_database)
        try:
            with connection:
                connection.execute(
                    """
                    CREATE TABLE member_accounts (
                        id INTEGER PRIMARY KEY,
                        email TEXT NOT NULL UNIQUE,
                        gamer_tag TEXT NOT NULL UNIQUE,
                        favorite_car TEXT NOT NULL,
                        password_hash TEXT NOT NULL,
                        verified_at TEXT,
                        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                    )
                    """
                )
                connection.execute(
                    """
                    INSERT INTO member_accounts
                        (email, gamer_tag, favorite_car, password_hash, verified_at)
                    VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP)
                    """,
                    (
                        site.FOUNDER_EMAIL,
                        "existing.founder",
                        "Nissan Silvia S15",
                        "unused-test-hash",
                    ),
                )
        finally:
            connection.close()

        site.DATABASE = legacy_database
        try:
            site.initialize_database()
            with site.get_db() as connection:
                founder = connection.execute(
                    """
                    SELECT user_email, gamer_tag, go_to_ride,
                           verified_at, verification_token_hash,
                           password_reset_token_hash, session_version
                    FROM users
                    WHERE user_email = ?
                    """,
                    (site.FOUNDER_EMAIL,),
                ).fetchone()
            self.assertEqual(founder["user_email"], site.FOUNDER_EMAIL)
            self.assertEqual(founder["gamer_tag"], "existing.founder")
            self.assertEqual(founder["go_to_ride"], "Nissan Silvia S15")
            self.assertIsNone(founder["verified_at"])
            self.assertIsNone(founder["verification_token_hash"])
            self.assertIsNone(founder["password_reset_token_hash"])
            self.assertEqual(founder["session_version"], 0)
        finally:
            site.DATABASE = test_database

    def test_existing_database_migrates_event_icons_and_member_account_id(self):
        test_database = site.DATABASE
        legacy_database = Path(self.database_dir.name) / "legacy.db"
        with sqlite3.connect(legacy_database) as connection:
            connection.execute(
                """
                CREATE TABLE members (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    gamer_tag TEXT NOT NULL COLLATE NOCASE UNIQUE,
                    favorite_car TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            connection.execute(
                "INSERT INTO members (gamer_tag, favorite_car) VALUES (?, ?)",
                ("existing.driver", "Nissan Silvia S15"),
            )
            connection.execute(
                """
                CREATE TABLE applications (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    account_id INTEGER NOT NULL,
                    applicant_name TEXT NOT NULL,
                    car_build TEXT NOT NULL,
                    applicant_email TEXT NOT NULL,
                    favorite_activity TEXT NOT NULL,
                    play_schedule TEXT NOT NULL,
                    notes TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    email_sent_at TEXT
                )
                """
            )
            connection.execute(
                """
                INSERT INTO applications (
                    account_id, applicant_name, car_build, applicant_email,
                    favorite_activity, play_schedule, notes, created_at
                ) VALUES (1, 'existing.driver', 'Silvia', 'existing@example.com',
                          'Cruises', 'Weekends', 'Legacy application', '2026-01-01 00:00:00')
                """
            )
            connection.execute(
                """
                CREATE TABLE club_events (
                    id TEXT PRIMARY KEY,
                    date TEXT NOT NULL,
                    title TEXT NOT NULL,
                    location TEXT NOT NULL,
                    description TEXT NOT NULL,
                    tag TEXT NOT NULL,
                    sort_order INTEGER NOT NULL
                )
                """
            )
            connection.executemany(
                """
                INSERT INTO club_events
                    (id, date, title, location, description, tag, sort_order)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        event["id"],
                        event["date"],
                        event["title"],
                        event["location"],
                        event["description"],
                        event["tag"],
                        order,
                    )
                    for order, event in enumerate(site.EVENTS)
                ],
            )
            connection.execute(
                """
                CREATE TABLE event_rsvps (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    event_id TEXT NOT NULL,
                    gamer_tag TEXT NOT NULL COLLATE NOCASE,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE(event_id, gamer_tag)
                )
                """
            )
            connection.execute(
                "INSERT INTO event_rsvps (event_id, gamer_tag) VALUES (?, ?)",
                ("night-cruise", "legacy.driver"),
            )
        connection.close()

        site.DATABASE = legacy_database
        try:
            site.initialize_database()
            with site.get_db() as connection:
                member_columns = {
                    row["name"] for row in connection.execute("PRAGMA table_info(members)")
                }
                icons = {
                    row["id"]: row["icon"]
                    for row in connection.execute("SELECT id, icon FROM events")
                }
                member_count = connection.execute(
                    "SELECT COUNT(*) FROM members"
                ).fetchone()[0]
                saved_application = connection.execute(
                    "SELECT notes, age, in_game_name FROM applications WHERE id = 1"
                ).fetchone()
                migrated_rsvp = connection.execute(
                    "SELECT event_id, gamer_tag FROM rsvps"
                ).fetchone()
            self.assertIn("account_id", member_columns)
            self.assertEqual(member_count, 1)
            self.assertEqual(saved_application["notes"], "Legacy application")
            self.assertIsNone(saved_application["age"])
            self.assertIsNone(saved_application["in_game_name"])
            self.assertEqual(migrated_rsvp["event_id"], "night-cruise")
            self.assertEqual(migrated_rsvp["gamer_tag"], "legacy.driver")
            self.assertEqual(
                icons,
                {
                    "night-cruise": "↗",
                    "meet-and-show": "✳",
                    "touge-session": "⌁",
                },
            )
        finally:
            site.DATABASE = test_database

    def test_signup_login_roster_and_rsvp(self):
        self.signup()
        self.login()

        club_page = self.client.get("/club")
        self.assertEqual(club_page.status_code, 200)
        self.assertIn(b"Skyred", club_page.data)
        self.assertIn(b"Saiyxn", club_page.data)
        self.assertIn(b"2 / OPEN INVITE", club_page.data)
        self.assertIn(b"Be the next driver to join the lineup.", club_page.data)

        token_match = re.search(
            rb'name="csrf_token" value="([^"]+)"', club_page.data
        )
        self.assertIsNotNone(token_match)
        data = {"csrf_token": token_match.group(1).decode(), "event_id": "night-cruise"}
        self.assertEqual(self.client.post("/rsvp", data=data).status_code, 302)
        self.assertIn(b"1 DRIVER GOING", self.client.get("/club").data)
        self.assertEqual(self.client.post("/rsvp", data=data).status_code, 302)
        page_after_removal = self.client.get("/club")
        self.assertIn(b"0 DRIVERS GOING", page_after_removal.data)
        self.assertIn(b"Your RSVP was removed.", page_after_removal.data)
        self.assertEqual(self.client.post("/rsvp", data=data).status_code, 302)
        self.assertIn(b"1 DRIVER GOING", self.client.get("/club").data)

    def test_founder_can_create_edit_and_delete_montage_event(self):
        self.signup(
            email="Skyred.AJ@gmail.com",
            gamer_tag="skyred.founder",
        )
        self.login(email="SKYRED.AJ@GMAIL.COM")

        page = self.client.get("/club")
        self.assertIn(b"FOUNDER MODE", page.data)
        self.assertIn(b"data-event-add", page.data)
        self.assertIn(b"data-event-edit", page.data)
        with self.client.session_transaction() as browser_session:
            csrf_token = browser_session["csrf_token"]
        headers = {"X-CSRF-Token": csrf_token}
        payload = {
            "category": "MONTAGE",
            "icon": "✦",
            "day": "SAT",
            "time": "22:15",
            "title": "Night Montage Session",
            "location": "City Center · Lobby 15",
            "description": "A late-night montage meetup.",
        }

        created = self.client.post("/api/events", json=payload, headers=headers)
        self.assertEqual(created.status_code, 201)
        self.assertEqual(created.json["category"], "MONTAGE")
        self.assertEqual(created.json["date"], "SAT · 22:15")
        event_id = created.json["id"]

        payload["title"] = "Updated Montage Session"
        updated = self.client.put(
            f"/api/events/{event_id}", json=payload, headers=headers
        )
        self.assertEqual(updated.status_code, 200)
        self.assertEqual(updated.json["title"], "Updated Montage Session")

        deleted = self.client.delete(f"/api/events/{event_id}", headers=headers)
        self.assertEqual(deleted.status_code, 204)
        self.assertNotIn(
            event_id,
            [event["id"] for event in self.client.get("/api/events").json],
        )

    def test_event_mutations_are_forbidden_for_guests_and_regular_users(self):
        payload = {
            "category": "DRIVE",
            "icon": "↗",
            "day": "SUN",
            "time": "21:00",
            "title": "Test Drive",
            "location": "West Mountain",
            "description": "Test event.",
        }
        for method in ("post", "put", "delete"):
            path = "/api/events" if method == "post" else "/api/events/missing"
            response = getattr(self.client, method)(path, json=payload)
            self.assertEqual(response.status_code, 403)

        self.signup()
        self.login()
        with self.client.session_transaction() as browser_session:
            csrf_token = browser_session["csrf_token"]
        headers = {"X-CSRF-Token": csrf_token}
        page = self.client.get("/club")
        self.assertNotIn(b"FOUNDER MODE", page.data)
        self.assertNotIn(b"data-event-add", page.data)
        self.assertNotIn(b"data-event-edit", page.data)
        for method in ("post", "put", "delete"):
            path = "/api/events" if method == "post" else "/api/events/missing"
            response = getattr(self.client, method)(
                path, json=payload, headers=headers
            )
            self.assertEqual(response.status_code, 403)

    def test_founder_event_api_rejects_invalid_data_and_missing_csrf(self):
        self.signup(
            email="skyred.aj@gmail.com",
            gamer_tag="skyred.founder",
        )
        self.login(email="skyred.aj@gmail.com")
        payload = {
            "category": "OTHER",
            "icon": "↗",
            "day": "FRI",
            "time": "20:30",
            "title": "Invalid category",
            "location": "Lobby",
            "description": "Not accepted.",
        }
        self.assertEqual(
            self.client.post("/api/events", json=payload).status_code, 403
        )
        with self.client.session_transaction() as browser_session:
            csrf_token = browser_session["csrf_token"]
        response = self.client.post(
            "/api/events",
            json=payload,
            headers={"X-CSRF-Token": csrf_token},
        )
        self.assertEqual(response.status_code, 400)

    def test_founder_controls_are_available_after_normal_signin(self):
        self.signup(
            email="skyred.aj@gmail.com",
            gamer_tag="skyred.founder",
        )
        self.login(email="skyred.aj@gmail.com")
        with self.client.session_transaction() as browser_session:
            self.assertEqual(browser_session["user_email"], "skyred.aj@gmail.com")
            self.assertEqual(browser_session["gamer_tag"], "skyred.founder")
            self.assertEqual(browser_session["go_to_ride"], "Nissan Silvia S15")
            self.assertTrue(browser_session["is_founder"])
        page = self.client.get("/club")
        self.assertIn(b"FOUNDER MODE", page.data)
        self.assertIn(b"data-event-add", page.data)

        with self.client.session_transaction() as browser_session:
            csrf_token = browser_session["csrf_token"]
        created = self.client.post(
            "/api/events",
            json={
                "category": "DRIVE",
                "icon": "↗",
                "day": "FRI",
                "time": "20:30",
                "title": "Should not be created",
                "location": "Lobby",
                "description": "Founder account.",
            },
            headers={"X-CSRF-Token": csrf_token},
        )
        self.assertEqual(created.status_code, 201)

    def test_founder_signup_requires_private_setup_token_and_consumes_it(self):
        signup_page = self.client.get("/account/signup")
        self.assertIn(b'name="founder_setup_token"', signup_page.data)
        csrf = self.csrf_token("/account/signup")
        payload = {
            "email": site.FOUNDER_EMAIL,
            "gamer_tag": "claimed.founder",
            "go_to_ride": "Nissan Silvia S15",
            "password": "a-strong-password-123",
            "confirm_password": "a-strong-password-123",
        }
        headers = {"X-CSRF-Token": csrf}
        with patch.object(site, "FOUNDER_SETUP_TOKEN", ""):
            disabled = self.client.post(
                "/api/signup",
                json=payload,
                headers=headers,
            )
        self.assertEqual(disabled.status_code, 503)
        self.assertIn("FOUNDER_SETUP_TOKEN", disabled.json["error"])

        with patch.object(site, "FOUNDER_SETUP_TOKEN", "private-setup-token"):
            missing_token = self.client.post(
                "/api/signup",
                json=payload,
                headers=headers,
            )
            self.assertEqual(missing_token.status_code, 403)
            self.assertIn("setup token", missing_token.json["error"])

            with patch.object(site, "send_signup_email"):
                created = self.client.post(
                    "/api/signup",
                    json={
                        **payload,
                        "founder_setup_token": "private-setup-token",
                    },
                    headers=headers,
                )
        self.assertEqual(created.status_code, 201)
        self.assertFalse(created.json["verification_required"])
        self.login(email=site.FOUNDER_EMAIL)
        self.assertIn(b"FOUNDER MODE", self.client.get("/club").data)

        with site.get_db() as connection:
            marker = connection.execute(
                "SELECT value FROM app_metadata WHERE key = ?",
                ("founder_account_bootstrapped_v1",),
            ).fetchone()
        self.assertEqual(marker["value"], "1")

    def test_application_is_saved_before_email_attempt_and_smtp_error_is_hidden(self):
        self.signup()
        self.login()
        payload, headers = self.application_payload()

        def fail_after_check(application):
            with site.get_db() as connection:
                saved = connection.execute(
                    "SELECT notes, in_game_name FROM applications WHERE id = ?",
                    (application["id"],),
                ).fetchone()
            self.assertEqual(saved["notes"], payload["notes"])
            self.assertEqual(saved["in_game_name"], payload["in_game_name"])
            raise site.smtplib.SMTPAuthenticationError(535, b"private smtp details")

        with patch.object(
            site, "send_application_email", side_effect=fail_after_check
        ) as send_application_email:
            response = self.client.post(
                "/api/apply", json=payload, headers=headers
            )

        self.assertEqual(response.status_code, 500)
        self.assertFalse(response.json["email_sent"])
        self.assertTrue(response.json["saved"])
        self.assertIn("saved", response.json["error"])
        self.assertNotIn(b"private smtp details", response.data)
        send_application_email.assert_called_once()
        with site.get_db() as connection:
            self.assertEqual(
                connection.execute("SELECT COUNT(*) FROM applications").fetchone()[0],
                1,
            )
            self.assertEqual(
                connection.execute("SELECT COUNT(*) FROM members").fetchone()[0],
                0,
            )

    def test_application_api_requires_login_and_csrf(self):
        payload = {"applicant_name": "Sample Applicant"}
        self.assertEqual(
            self.client.post("/api/apply", json=payload).status_code,
            401,
        )
        self.signup()
        self.login()
        response = self.client.post("/api/apply", json=payload)
        self.assertEqual(response.status_code, 403)
        with site.get_db() as connection:
            self.assertEqual(
                connection.execute("SELECT COUNT(*) FROM applications").fetchone()[0],
                0,
            )

    def test_application_api_rejects_invalid_requirements_without_saving(self):
        self.signup()
        self.login()
        invalid_payloads = (
            {"age": 15},
            {"age": "not an age"},
            {"in_game_name": "smoke.driver"},
            {"active_player_agreed": "false"},
            {"facebook_profile_url": "https://example.com/profile"},
            {"contact_number": "123"},
            {"id_type": "Passport"},
            {"notes": "x" * 501},
        )
        for overrides in invalid_payloads:
            with self.subTest(overrides=overrides):
                payload, headers = self.application_payload(**overrides)
                response = self.client.post(
                    "/api/apply", json=payload, headers=headers
                )
                self.assertEqual(response.status_code, 400)
                self.assertIn("error", response.json)
        with site.get_db() as connection:
            self.assertEqual(
                connection.execute("SELECT COUNT(*) FROM applications").fetchone()[0],
                0,
            )

    def test_application_success_updates_email_status_and_roster(self):
        self.signup()
        self.login()
        page = self.client.get("/club")
        self.assertIn(
            b'name="final_reminder_agreed" type="checkbox" value="true" required',
            page.data,
        )
        payload, headers = self.application_payload(
            applicant_name=" Sample Applicant ",
            applicant_email="attacker@example.com",
            gamer_tag="spoofed.tag",
            go_to_ride="spoofed ride",
            play_schedule=" Weekends ",
            notes=" I enjoy driving with the crew. ",
        )
        with patch.object(site, "send_application_email") as send_application_email:
            response = self.client.post(
                "/api/apply", json=payload, headers=headers
            )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json["email_sent"])
        email_application = send_application_email.call_args.args[0]
        self.assertEqual(email_application["applicant_email"], "driver@example.com")
        self.assertEqual(email_application["gamer_tag"], "smoke.driver")
        self.assertEqual(email_application["go_to_ride"], "Nissan Silvia S15")
        self.assertEqual(email_application["applicant_name"], "Sample Applicant")
        self.assertEqual(email_application["in_game_name"], "MSS • smoke.driver")
        self.assertEqual(email_application["favorite_activity"], "Cruises")
        self.assertEqual(email_application["play_schedule"], "Weekends")
        self.assertEqual(email_application["notes"], "I enjoy driving with the crew.")
        self.assertIn("agreement_timestamp", email_application)
        duplicate, duplicate_headers = self.application_payload()
        self.assertEqual(
            self.client.post(
                "/api/apply", json=duplicate, headers=duplicate_headers
            ).status_code,
            409,
        )
        with site.get_db() as connection:
            saved = connection.execute(
                """
                SELECT email_sent_at, status, age, facebook_profile_url, id_agreed,
                       applicant_email, account_gamer_tag, go_to_ride
                FROM applications
                """
            ).fetchone()
            self.assertIsNotNone(saved["email_sent_at"])
            self.assertEqual(saved["status"], "pending")
            self.assertEqual(saved["age"], 19)
            self.assertEqual(
                saved["facebook_profile_url"],
                "https://www.facebook.com/smoke.driver",
            )
            self.assertEqual(saved["id_agreed"], 1)
            self.assertEqual(saved["applicant_email"], "driver@example.com")
            self.assertEqual(saved["account_gamer_tag"], "smoke.driver")
            self.assertEqual(saved["go_to_ride"], "Nissan Silvia S15")
            self.assertEqual(
                connection.execute("SELECT COUNT(*) FROM members").fetchone()[0],
                0,
            )

    def test_founder_inbox_reviews_applications_and_rsvps(self):
        unauthenticated = site.app.test_client()
        self.assertEqual(unauthenticated.get("/inbox").status_code, 302)
        self.signup()
        self.login()
        payload, headers = self.application_payload()
        with patch.object(site, "send_application_email"):
            application = self.client.post(
                "/api/apply", json=payload, headers=headers
            )
        self.assertEqual(application.status_code, 200)

        club_page = self.client.get("/club")
        csrf_token = re.search(
            rb'name="csrf_token" value="([^"]+)', club_page.data
        ).group(1).decode()
        rsvp = self.client.post(
            "/rsvp",
            data={
                "csrf_token": csrf_token,
                "event_id": "night-cruise",
            },
        )
        self.assertEqual(rsvp.status_code, 302)
        self.assertEqual(self.client.get("/inbox").status_code, 403)
        with self.client.session_transaction() as browser_session:
            member_csrf = browser_session["csrf_token"]
        self.assertEqual(
            self.client.post(
                "/inbox/rsvp/1/approve",
                data={"csrf_token": member_csrf},
            ).status_code,
            403,
        )

        founder_client = site.app.test_client()
        signup_page = founder_client.get("/account/signup")
        founder_csrf = re.search(
            rb'name="csrf_token" value="([^"]+)', signup_page.data
        ).group(1).decode()
        with patch.object(site, "FOUNDER_SETUP_TOKEN", "private-test-token"):
            with patch.object(site, "send_signup_email"):
                created = founder_client.post(
                    "/api/signup",
                    json={
                        "email": site.FOUNDER_EMAIL.upper(),
                        "gamer_tag": "inbox.founder",
                        "go_to_ride": "Nissan Silvia S15",
                        "password": "a-strong-password-123",
                        "confirm_password": "a-strong-password-123",
                        "founder_setup_token": "private-test-token",
                    },
                    headers={"X-CSRF-Token": founder_csrf},
                )
        self.assertEqual(created.status_code, 201)

        login_page = founder_client.get("/account/login")
        founder_csrf = re.search(
            rb'name="csrf_token" value="([^"]+)', login_page.data
        ).group(1).decode()
        login = founder_client.post(
            "/api/signin",
            json={
                "email": site.FOUNDER_EMAIL,
                "password": "a-strong-password-123",
            },
            headers={"X-CSRF-Token": founder_csrf},
        )
        self.assertEqual(login.status_code, 200)
        inbox_response = founder_client.get("/inbox")
        self.assertEqual(inbox_response.status_code, 200)
        self.assertIn(b"MEMBERSHIP APPLICATION", inbox_response.data)
        self.assertIn(b"EVENT RSVP", inbox_response.data)
        self.assertIn(b"Sample Applicant", inbox_response.data)
        self.assertIn(b"Nissan Silvia S15", inbox_response.data)

        founder_page = founder_client.get("/club")
        self.assertIn(b'href="/inbox">INBOX', founder_page.data)
        self.assertNotIn(b"CLUB APPLICATION", founder_page.data)
        founder_csrf = re.search(
            rb'name="csrf_token" value="([^"]+)', inbox_response.data
        ).group(1).decode()
        with site.get_db() as connection:
            application_id = connection.execute(
                "SELECT id FROM applications"
            ).fetchone()["id"]
            rsvp_id = connection.execute("SELECT id FROM rsvps").fetchone()["id"]

        approved = founder_client.post(
            f"/inbox/application/{application_id}/approve",
            data={"csrf_token": founder_csrf},
        )
        self.assertEqual(approved.status_code, 302)
        declined = founder_client.post(
            f"/inbox/rsvp/{rsvp_id}/decline",
            data={"csrf_token": founder_csrf},
        )
        self.assertEqual(declined.status_code, 302)
        with site.get_db() as connection:
            member = connection.execute(
                "SELECT gamer_tag, favorite_car FROM members"
            ).fetchone()
            application_status = connection.execute(
                "SELECT status FROM applications"
            ).fetchone()["status"]
            rsvp_status = connection.execute(
                "SELECT status FROM rsvps"
            ).fetchone()["status"]
        self.assertEqual(member["gamer_tag"], "MSS • smoke.driver")
        self.assertEqual(member["favorite_car"], "Nissan Silvia S15")
        self.assertEqual(application_status, "approved")
        self.assertEqual(rsvp_status, "declined")

    def test_application_email_has_requested_headers_and_content(self):
        application = {
            "applicant_name": "Sample Applicant",
            "applicant_email": "driver@example.com",
            "gamer_tag": "smoke.driver",
            "go_to_ride": "Nissan Silvia S15",
            "age": 19,
            "active_player_agreed": True,
            "respectful_conduct_agreed": True,
            "teamwork_agreed": True,
            "in_game_name": "MSS • smoke.driver",
            "gc_nickname": "smoke.driver",
            "favorite_activity": "Cruises",
            "play_schedule": "Weekends",
            "notes": "Clean runs.",
            "group_chat_agreed": True,
            "main_account_confirmed": True,
            "facebook_profile_url": "https://www.facebook.com/smoke.driver",
            "contact_number": "+1 555 123 4567",
            "id_type": "School ID",
            "id_agreed": True,
            "final_reminder_agreed": True,
            "agreement_timestamp": "2026-01-02 03:04:05 UTC",
        }
        with (
            patch.dict(os.environ, {"GMAIL_APP_PASSWORD": "test-app-password"}),
            patch.object(site, "FOUNDER_EMAIL", "founder@example.com"),
            patch.object(site, "SMTP_SENDER_EMAIL", "sender@example.com"),
            patch.object(site.smtplib, "SMTP_SSL") as smtp_ssl,
        ):
            site.send_application_email(application)

        smtp = smtp_ssl.return_value.__enter__.return_value
        call_args, call_kwargs = smtp_ssl.call_args
        self.assertEqual(call_args, ("smtp.gmail.com", 465))
        self.assertEqual(call_kwargs["timeout"], 15)
        self.assertIsNotNone(call_kwargs["context"])
        smtp.login.assert_called_once_with("sender@example.com", "test-app-password")
        message = smtp.send_message.call_args.args[0]
        self.assertEqual(
            message["Subject"],
            "[MSS Club Application] MSS • smoke.driver — Nissan Silvia S15 (Age 19)",
        )
        self.assertEqual(message["To"], "founder@example.com")
        self.assertEqual(message["Reply-To"], "driver@example.com")
        for field in (
            "PLAYER ACCOUNT",
            "Email: driver@example.com",
            "CPM2 Gamer Tag: smoke.driver",
            "Go-To Ride: Nissan Silvia S15",
            "Full Name: Sample Applicant",
            "Age: 19",
            "In-Game Name: MSS • smoke.driver",
            "Favorite Activity: Cruises",
            "Usual Play Schedule: Weekends",
            "Anything Else: Clean runs.",
            "Facebook Profile: https://www.facebook.com/smoke.driver",
            "Contact Number: +1 555 123 4567",
            "Valid ID Type: School ID",
            "Agreed at (UTC): 2026-01-02 03:04:05 UTC",
        ):
            self.assertIn(field, message.get_content())

    def test_password_reset_email_targets_the_account_inbox(self):
        with patch.object(site, "send_gmail_message") as send_gmail_message:
            site.send_password_reset_email(
                "driver@example.com",
                "one-time-reset-code",
            )

        message = send_gmail_message.call_args.args[0]
        self.assertEqual(message["To"], "driver@example.com")
        self.assertIn("one-time-reset-code", message.get_content())
        self.assertIn("expires in 15 minutes", message.get_content())

    def test_founder_verification_endpoints_are_removed(self):
        self.assertEqual(
            self.client.get("/account/founder-verification").status_code,
            404,
        )
        self.assertEqual(
            self.client.post("/account/founder-verification").status_code,
            404,
        )

    def test_application_validation_and_rate_limit(self):
        self.signup()
        self.login()
        payload, headers = self.application_payload(final_reminder_agreed=False)
        unagreed = self.client.post("/api/apply", json=payload, headers=headers)
        self.assertEqual(unagreed.status_code, 400)
        self.assertIn("agree", unagreed.json["error"])

        payload, headers = self.application_payload(notes="x" * 501)
        invalid = self.client.post("/api/apply", json=payload, headers=headers)
        self.assertEqual(invalid.status_code, 400)
        self.assertIn("500 characters", invalid.json["error"])

        payload, headers = self.application_payload()
        payload.pop("play_schedule")
        invalid = self.client.post("/api/apply", json=payload, headers=headers)
        self.assertEqual(invalid.status_code, 400)

        payload, headers = self.application_payload()
        with patch.object(
            site, "send_application_email", side_effect=RuntimeError("not configured")
        ):
            for _ in range(site.APPLICATION_RATE_LIMIT):
                self.assertEqual(
                    self.client.post(
                        "/api/apply", json=payload, headers=headers
                    ).status_code,
                    500,
                )
                with site.get_db() as connection:
                    connection.execute(
                        "UPDATE applications SET status = 'declined'"
                    )
            limited = self.client.post(
                "/api/apply", json=payload, headers=headers
            )
        self.assertEqual(limited.status_code, 429)
        with site.get_db() as connection:
            self.assertEqual(
                connection.execute("SELECT COUNT(*) FROM applications").fetchone()[0],
                site.APPLICATION_RATE_LIMIT,
            )

    def test_invalid_csrf_does_not_create_account(self):
        response = self.client.post(
            "/account/signup",
            data={
                "csrf_token": "invalid",
                "email": "driver@example.com",
                "gamer_tag": "smoke.driver",
                "go_to_ride": "Nissan Silvia S15",
                "password": "a-strong-password-123",
                "confirm_password": "a-strong-password-123",
            },
        )
        self.assertEqual(response.status_code, 302)
        with site.get_db() as connection:
            account_count = connection.execute(
                "SELECT COUNT(*) FROM users"
            ).fetchone()[0]
        self.assertEqual(account_count, 0)


if __name__ == "__main__":
    unittest.main()
