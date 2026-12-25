"""Real PostgreSQL persistence and tenant-boundary tests for PH-10.3.1."""
import os
import unittest
from uuid import UUID, uuid4

import psycopg

from app.support_operations import list_notifications, notification_summary, retry_dead_notification
from app.support_sla_monitor import process_due_breaches
from app.support_sla_dashboard import sla_dashboard_summary, list_sla_tickets, sla_ticket_audit
from app.tickets import (
    add_ticket_reply,
    create_ticket,
    get_ticket,
    list_customer_tickets,
    update_ticket,
)


@unittest.skipUnless(os.getenv('PICHO_RUN_DB_INTEGRATION') == '1', 'requires dedicated PostgreSQL integration job')
class SupportTicketPersistenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tenant_a = str(uuid4())
        cls.tenant_b = str(uuid4())
        cls.calendar_id = uuid4()
        with psycopg.connect(
            host=os.getenv("PGHOST", "127.0.0.1"),
            port=int(os.getenv("PGPORT", "5432")),
            dbname=os.getenv("PGDATABASE", "picho"),
            user=os.getenv("PGUSER", "picho"),
            password=os.getenv("PGPASSWORD", ""),
        ) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "INSERT INTO picho_tenants (id,name,slug) VALUES (%s,%s,%s),(%s,%s,%s)",
                    (cls.tenant_a, "Ticket Test A", "ticket-test-" + cls.tenant_a[:8],
                     cls.tenant_b, "Ticket Test B", "ticket-test-" + cls.tenant_b[:8]),
                )
                cursor.execute(
                    """INSERT INTO picho_support_business_calendars
                       (id,name,timezone,is_default) VALUES (%s,'CI support weekdays','UTC',TRUE)""",
                    (cls.calendar_id,),
                )
                for weekday in range(5):
                    cursor.execute(
                        """INSERT INTO picho_support_business_hours
                           (id,calendar_id,weekday,opens_at,closes_at)
                           VALUES (%s,%s,%s,'09:00','17:00')""",
                        (uuid4(), cls.calendar_id, weekday),
                    )
                for priority in ("low", "normal", "high", "urgent"):
                    cursor.execute(
                        """INSERT INTO picho_support_sla_policies
                           (id,priority,response_target_minutes,resolution_target_minutes,
                            business_calendar_id)
                           VALUES (%s,%s,60,480,%s)""",
                        (uuid4(), priority, cls.calendar_id),
                    )

    @classmethod
    def tearDownClass(cls):
        with psycopg.connect(
            host=os.getenv("PGHOST", "127.0.0.1"),
            port=int(os.getenv("PGPORT", "5432")),
            dbname=os.getenv("PGDATABASE", "picho"),
            user=os.getenv("PGUSER", "picho"),
            password=os.getenv("PGPASSWORD", ""),
        ) as connection:
            with connection.cursor() as cursor:
                cursor.execute("DELETE FROM picho_tenants WHERE id IN (%s,%s)",
                               (cls.tenant_a, cls.tenant_b))
                cursor.execute("DELETE FROM picho_support_sla_policies WHERE tenant_id IS NULL")
                cursor.execute("DELETE FROM picho_support_business_calendars WHERE id=%s",
                               (cls.calendar_id,))

    def test_ticket_persistence_visibility_and_tenant_isolation(self):
        ticket = create_ticket(
            self.tenant_a, "customer-a@example.test", "Website unavailable",
            "website", "high", "The homepage returns an error.",
        )
        ticket_id = ticket["id"]
        with psycopg.connect(
            host=os.getenv("PGHOST", "127.0.0.1"),
            port=int(os.getenv("PGPORT", "5432")),
            dbname=os.getenv("PGDATABASE", "picho"),
            user=os.getenv("PGUSER", "picho"),
            password=os.getenv("PGPASSWORD", ""),
        ) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT recipient_kind,event_type,recipient_email FROM picho_notification_outbox WHERE ticket_id=%s",
                    (ticket_id,),
                )
                initial_events = cursor.fetchall()
        self.assertEqual(len(initial_events), 1)
        self.assertEqual(initial_events[0][0], "support")
        self.assertEqual(initial_events[0][1], "ticket_created")

        self.assertIn(ticket_id, [row['id'] for row in list_customer_tickets(self.tenant_a)])
        self.assertEqual(list_customer_tickets(self.tenant_b), [])
        self.assertIsNone(get_ticket(UUID(ticket_id),
                                     tenant_id=self.tenant_b, include_internal=False))

        self.assertIsNone(add_ticket_reply(
            UUID(ticket_id), self.tenant_b,
            "customer-b@example.test", "customer", "Trying to access another tenant ticket.",
        ))

        add_ticket_reply(UUID(ticket_id), None,
                         "operator@example.test", "operator",
                         "Internal investigation note.", internal_note=True)
        customer_view = get_ticket(UUID(ticket_id),
                                   tenant_id=self.tenant_a, include_internal=False)
        admin_view = get_ticket(UUID(ticket_id), include_internal=True)
        self.assertEqual(len(customer_view["replies"]), 1)
        self.assertEqual(len(admin_view["replies"]), 2)
        self.assertFalse(any(reply["internal_note"] for reply in customer_view["replies"]))
        self.assertTrue(any(reply["internal_note"] for reply in admin_view["replies"]))
        with psycopg.connect(
            host=os.getenv("PGHOST", "127.0.0.1"),
            port=int(os.getenv("PGPORT", "5432")),
            dbname=os.getenv("PGDATABASE", "picho"),
            user=os.getenv("PGUSER", "picho"),
            password=os.getenv("PGPASSWORD", ""),
        ) as connection:
            with connection.cursor() as cursor:
                cursor.execute("SELECT COUNT(*) FROM picho_notification_outbox WHERE ticket_id=%s", (ticket_id,))
                self.assertEqual(cursor.fetchone()[0], 1)  # private notes never notify

        add_ticket_reply(UUID(ticket_id), None,
                         "operator@example.test", "operator",
                         "We are investigating.", internal_note=False)
        self.assertEqual(get_ticket(UUID(ticket_id))["status"], "waiting_customer")
        with psycopg.connect(
            host=os.getenv("PGHOST", "127.0.0.1"),
            port=int(os.getenv("PGPORT", "5432")),
            dbname=os.getenv("PGDATABASE", "picho"),
            user=os.getenv("PGUSER", "picho"),
            password=os.getenv("PGPASSWORD", ""),
        ) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT recipient_kind,recipient_email,event_type FROM picho_notification_outbox WHERE ticket_id=%s ORDER BY created_at",
                    (ticket_id,),
                )
                events = cursor.fetchall()
        self.assertEqual(len(events), 2)
        self.assertEqual(events[1][0], "customer")
        self.assertEqual(events[1][1], "customer-a@example.test")
        self.assertEqual(events[1][2], "operator_replied")

        add_ticket_reply(UUID(ticket_id), self.tenant_a,
                         "customer-a@example.test", "customer", "Additional details.")
        self.assertEqual(get_ticket(UUID(ticket_id))["status"], "open")
        with psycopg.connect(
            host=os.getenv("PGHOST", "127.0.0.1"),
            port=int(os.getenv("PGPORT", "5432")),
            dbname=os.getenv("PGDATABASE", "picho"),
            user=os.getenv("PGUSER", "picho"),
            password=os.getenv("PGPASSWORD", ""),
        ) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT recipient_kind,event_type FROM picho_notification_outbox WHERE ticket_id=%s ORDER BY created_at",
                    (ticket_id,),
                )
                events = cursor.fetchall()
        self.assertEqual(len(events), 3)
        self.assertEqual(events[2][0], "support")
        self.assertEqual(events[2][1], "customer_replied")

        # Exercise PH-10.3.3 operator visibility and dead-letter requeue.
        with psycopg.connect(
            host=os.getenv("PGHOST", "127.0.0.1"),
            port=int(os.getenv("PGPORT", "5432")),
            dbname=os.getenv("PGDATABASE", "picho"),
            user=os.getenv("PGUSER", "picho"),
            password=os.getenv("PGPASSWORD", ""),
        ) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "UPDATE picho_notification_outbox SET status='dead',attempts=8,last_error='smtp unavailable' WHERE ticket_id=%s",
                    (ticket_id,),
                )
                cursor.execute(
                    "SELECT id FROM picho_notification_outbox WHERE ticket_id=%s ORDER BY created_at LIMIT 1",
                    (ticket_id,),
                )
                dead_event_id = cursor.fetchone()[0]
        visible = list_notifications(status="dead", limit=100, offset=0)
        self.assertTrue(any(row["id"] == str(dead_event_id) for row in visible))
        self.assertTrue(all("payload" not in row for row in visible))
        self.assertGreaterEqual(notification_summary()["dead"], 1)
        retried = retry_dead_notification(dead_event_id)
        self.assertEqual(retried["status"], "pending")
        self.assertEqual(retried["attempts"], 0)
        self.assertIsNone(retry_dead_notification(dead_event_id))

        updated = update_ticket(UUID(ticket_id), status="in_progress",
                                priority="urgent", assigned_to="agent@example.test",
                                set_assigned_to=True)
        self.assertEqual(updated["status"], "in_progress")
        self.assertEqual(updated["priority"], "urgent")
        self.assertEqual(updated["assigned_to"], "agent@example.test")

    def test_ticket_events_drive_sla_response_pause_resolution_and_reopen(self):
        ticket = create_ticket(
            self.tenant_a, "sla-lifecycle@example.test", "Lifecycle verification",
            "technical", "high", "Exercise the full ticket SLA lifecycle.",
        )
        ticket_id = UUID(ticket["id"])

        add_ticket_reply(ticket_id, None, "operator@example.test", "operator",
                         "Private investigation note.", internal_note=True)
        with psycopg.connect(
            host=os.getenv("PGHOST", "127.0.0.1"),
            port=int(os.getenv("PGPORT", "5432")),
            dbname=os.getenv("PGDATABASE", "picho"),
            user=os.getenv("PGUSER", "picho"),
            password=os.getenv("PGPASSWORD", ""),
        ) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT first_responded_at,state FROM picho_support_ticket_sla WHERE ticket_id=%s",
                    (ticket_id,),
                )
                self.assertEqual(cursor.fetchone(), (None, "active"))

        add_ticket_reply(ticket_id, None, "operator@example.test", "operator",
                         "We are investigating the issue.", internal_note=False)
        with psycopg.connect(
            host=os.getenv("PGHOST", "127.0.0.1"),
            port=int(os.getenv("PGPORT", "5432")),
            dbname=os.getenv("PGDATABASE", "picho"),
            user=os.getenv("PGUSER", "picho"),
            password=os.getenv("PGPASSWORD", ""),
        ) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT first_responded_at,state FROM picho_support_ticket_sla WHERE ticket_id=%s",
                    (ticket_id,),
                )
                first_response, state = cursor.fetchone()
                self.assertIsNotNone(first_response)
                self.assertEqual(state, "paused")
        self.assertIn(
            str(ticket_id),
            [row["ticket_id"] for row in list_sla_tickets(bucket="paused")],
        )
        self.assertGreaterEqual(sla_dashboard_summary()["paused"], 1)

        add_ticket_reply(ticket_id, self.tenant_a, "customer@example.test", "customer",
                         "Thanks, here are more details.")
        with psycopg.connect(
            host=os.getenv("PGHOST", "127.0.0.1"),
            port=int(os.getenv("PGPORT", "5432")),
            dbname=os.getenv("PGDATABASE", "picho"),
            user=os.getenv("PGUSER", "picho"),
            password=os.getenv("PGPASSWORD", ""),
        ) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT state,paused_at,accumulated_pause_seconds FROM picho_support_ticket_sla WHERE ticket_id=%s",
                    (ticket_id,),
                )
                state, paused_at, paused_seconds = cursor.fetchone()
                self.assertEqual(state, "active")
                self.assertIsNone(paused_at)
                self.assertGreaterEqual(paused_seconds, 0)

        update_ticket(ticket_id, status="resolved")
        with psycopg.connect(
            host=os.getenv("PGHOST", "127.0.0.1"),
            port=int(os.getenv("PGPORT", "5432")),
            dbname=os.getenv("PGDATABASE", "picho"),
            user=os.getenv("PGUSER", "picho"),
            password=os.getenv("PGPASSWORD", ""),
        ) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT state,resolved_at FROM picho_support_ticket_sla WHERE ticket_id=%s",
                    (ticket_id,),
                )
                state, resolved_at = cursor.fetchone()
                self.assertEqual(state, "completed")
                self.assertIsNotNone(resolved_at)

        update_ticket(ticket_id, status="open", priority="urgent")
        with psycopg.connect(
            host=os.getenv("PGHOST", "127.0.0.1"),
            port=int(os.getenv("PGPORT", "5432")),
            dbname=os.getenv("PGDATABASE", "picho"),
            user=os.getenv("PGUSER", "picho"),
            password=os.getenv("PGPASSWORD", ""),
        ) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """SELECT state,resolved_at,priority,first_responded_at,
                              resolution_due_at>NOW()
                       FROM picho_support_ticket_sla WHERE ticket_id=%s""",
                    (ticket_id,),
                )
                state, resolved_at, priority, first_response, deadline_future = cursor.fetchone()
                self.assertEqual(state, "active")
                self.assertIsNone(resolved_at)
                self.assertEqual(priority, "urgent")
                self.assertIsNotNone(first_response)
                self.assertTrue(deadline_future)

    def test_closed_ticket_rejects_new_replies(self):
        ticket = create_ticket(
            self.tenant_a, "customer-a@example.test", "Account access issue",
            "account", "normal", "I cannot access my account.",
        )
        update_ticket(UUID(ticket["id"]), status="closed")
        with self.assertRaisesRegex(ValueError, "ticket_is_closed"):
            add_ticket_reply(UUID(ticket["id"]), self.tenant_a,
                             "customer-a@example.test", "customer", "Please reopen.")


    def test_sla_policy_state_and_audit_schema(self):
        ticket = create_ticket(
            self.tenant_a, "sla-customer@example.test", "SLA schema validation",
            "technical", "normal", "Validate the SLA foundation.",
        )
        ticket_id = UUID(ticket["id"])
        policy_id = uuid4()
        with psycopg.connect(
            host=os.getenv("PGHOST", "127.0.0.1"),
            port=int(os.getenv("PGPORT", "5432")),
            dbname=os.getenv("PGDATABASE", "picho"),
            user=os.getenv("PGUSER", "picho"),
            password=os.getenv("PGPASSWORD", ""),
        ) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """INSERT INTO picho_support_sla_policies
                       (id,tenant_id,priority,response_target_minutes,resolution_target_minutes)
                       VALUES (%s,%s,'normal',60,480)""",
                    (policy_id, self.tenant_a),
                )
                cursor.execute(
                    """UPDATE picho_support_ticket_sla
                       SET policy_id=%s,priority='normal',response_target_minutes=60,
                           resolution_target_minutes=480
                       WHERE ticket_id=%s""",
                    (policy_id, ticket_id),
                )
                cursor.execute(
                    """INSERT INTO picho_support_sla_audit_events
                       (id,ticket_id,event_type,actor_role,actor_identifier,details)
                       VALUES (%s,%s,'policy_assigned','system','sla-engine',
                               '{"priority":"normal"}'::jsonb)""",
                    (uuid4(), ticket_id),
                )
                cursor.execute(
                    """SELECT p.priority,s.state,s.response_target_minutes,
                              s.resolution_target_minutes,a.event_type
                       FROM picho_support_ticket_sla s
                       JOIN picho_support_sla_policies p ON p.id=s.policy_id
                       JOIN picho_support_sla_audit_events a ON a.ticket_id=s.ticket_id
                       WHERE s.ticket_id=%s
                       ORDER BY a.occurred_at DESC LIMIT 1""",
                    (ticket_id,),
                )
                row = cursor.fetchone()
                self.assertEqual(row, ("normal", "active", 60, 480, "policy_assigned"))

        # A second policy for the same tenant and priority is rejected.
        with self.assertRaises(psycopg.errors.UniqueViolation):
            with psycopg.connect(
                host=os.getenv("PGHOST", "127.0.0.1"),
                port=int(os.getenv("PGPORT", "5432")),
                dbname=os.getenv("PGDATABASE", "picho"),
                user=os.getenv("PGUSER", "picho"),
                password=os.getenv("PGPASSWORD", ""),
            ) as connection:
                with connection.cursor() as cursor:
                    cursor.execute(
                        """INSERT INTO picho_support_sla_policies
                           (id,tenant_id,priority,response_target_minutes,resolution_target_minutes)
                           VALUES (%s,%s,'normal',30,240)""",
                        (uuid4(), self.tenant_a),
                    )

        with self.assertRaises(psycopg.errors.CheckViolation):
            with psycopg.connect(
                host=os.getenv("PGHOST", "127.0.0.1"),
                port=int(os.getenv("PGPORT", "5432")),
                dbname=os.getenv("PGDATABASE", "picho"),
                user=os.getenv("PGUSER", "picho"),
                password=os.getenv("PGPASSWORD", ""),
            ) as connection:
                with connection.cursor() as cursor:
                    cursor.execute(
                        """INSERT INTO picho_support_sla_policies
                           (id,priority,response_target_minutes,resolution_target_minutes)
                           VALUES (%s,'urgent',0,60)""",
                        (uuid4(),),
                    )


    def test_business_calendar_and_policy_linkage(self):
        calendar_id = uuid4()
        policy_id = uuid4()
        with psycopg.connect(
            host=os.getenv("PGHOST", "127.0.0.1"),
            port=int(os.getenv("PGPORT", "5432")),
            dbname=os.getenv("PGDATABASE", "picho"),
            user=os.getenv("PGUSER", "picho"),
            password=os.getenv("PGPASSWORD", ""),
        ) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """INSERT INTO picho_support_business_calendars
                       (id,tenant_id,name,timezone,is_default)
                       VALUES (%s,%s,'Support weekdays','Asia/Kolkata',TRUE)""",
                    (calendar_id, self.tenant_a),
                )
                for weekday in range(5):
                    cursor.execute(
                        """INSERT INTO picho_support_business_hours
                           (id,calendar_id,weekday,opens_at,closes_at)
                           VALUES (%s,%s,%s,'09:00','17:00')""",
                        (uuid4(), calendar_id, weekday),
                    )
                cursor.execute(
                    """INSERT INTO picho_support_business_holidays
                       (id,calendar_id,holiday_date,name)
                       VALUES (%s,%s,'2026-01-26','Republic Day')""",
                    (uuid4(), calendar_id),
                )
                cursor.execute(
                    """INSERT INTO picho_support_sla_policies
                       (id,tenant_id,priority,response_target_minutes,
                        resolution_target_minutes,business_calendar_id)
                       VALUES (%s,%s,'urgent',15,240,%s)""",
                    (policy_id, self.tenant_a, calendar_id),
                )
                cursor.execute(
                    """SELECT c.timezone,COUNT(h.id),COUNT(DISTINCT b.holiday_date),
                              p.business_calendar_id
                       FROM picho_support_business_calendars c
                       JOIN picho_support_business_hours h ON h.calendar_id=c.id
                       JOIN picho_support_business_holidays b ON b.calendar_id=c.id
                       JOIN picho_support_sla_policies p ON p.business_calendar_id=c.id
                       WHERE c.id=%s
                       GROUP BY c.timezone,p.business_calendar_id""",
                    (calendar_id,),
                )
                row = cursor.fetchone()
                self.assertEqual(row, ("Asia/Kolkata", 5, 1, calendar_id))



    def test_sla_monitor_marks_breaches_and_enqueues_internal_alerts_once(self):
        ticket = create_ticket(
            self.tenant_a, "sla-monitor@example.test", "SLA breach monitor",
            "technical", "urgent", "Validate breach escalation.",
        )
        ticket_id = UUID(ticket["id"])
        with psycopg.connect(
            host=os.getenv("PGHOST", "127.0.0.1"),
            port=int(os.getenv("PGPORT", "5432")),
            dbname=os.getenv("PGDATABASE", "picho"),
            user=os.getenv("PGUSER", "picho"),
            password=os.getenv("PGPASSWORD", ""),
        ) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """UPDATE picho_support_ticket_sla
                       SET first_response_due_at=NOW()-INTERVAL '2 minutes',
                           resolution_due_at=NOW()-INTERVAL '1 minute'
                       WHERE ticket_id=%s""",
                    (ticket_id,),
                )

        self.assertEqual(process_due_breaches(), 2)
        self.assertEqual(process_due_breaches(), 0)
        with psycopg.connect(
            host=os.getenv("PGHOST", "127.0.0.1"),
            port=int(os.getenv("PGPORT", "5432")),
            dbname=os.getenv("PGDATABASE", "picho"),
            user=os.getenv("PGUSER", "picho"),
            password=os.getenv("PGPASSWORD", ""),
        ) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """SELECT recipient_kind,event_type FROM picho_notification_outbox
                       WHERE ticket_id=%s AND event_type IN
                       ('sla_response_breached','sla_resolution_breached')
                       ORDER BY event_type""",
                    (ticket_id,),
                )
                events = cursor.fetchall()
                cursor.execute(
                    """SELECT event_type FROM picho_support_sla_audit_events
                       WHERE ticket_id=%s AND event_type IN
                       ('response_breached','resolution_breached') ORDER BY event_type""",
                    (ticket_id,),
                )
                audits = cursor.fetchall()
        self.assertEqual(events, [
            ("support", "sla_resolution_breached"),
            ("support", "sla_response_breached"),
        ])
        self.assertEqual(audits, [
            ("resolution_breached",),
            ("response_breached",),
        ])


    def test_sla_warning_and_tiered_escalation_are_business_time_idempotent(self):
        ticket = create_ticket(
            self.tenant_a, "sla-tier@example.test", "SLA tier test",
            "technical", "urgent", "Validate warning and escalation tiers.",
        )
        ticket_id = UUID(ticket["id"])
        calendar_id = uuid4()
        warning_rule = uuid4()
        escalation_rule = uuid4()
        with psycopg.connect(
            host=os.getenv("PGHOST", "127.0.0.1"),
            port=int(os.getenv("PGPORT", "5432")),
            dbname=os.getenv("PGDATABASE", "picho"),
            user=os.getenv("PGUSER", "picho"),
            password=os.getenv("PGPASSWORD", ""),
        ) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """INSERT INTO picho_support_business_calendars
                       (id,tenant_id,name,timezone,is_default)
                       VALUES (%s,%s,'SLA tier test','UTC',FALSE)""",
                    (calendar_id, self.tenant_a),
                )
                for weekday in range(7):
                    cursor.execute(
                        """INSERT INTO picho_support_business_hours
                           (id,calendar_id,weekday,opens_at,closes_at)
                           VALUES (%s,%s,%s,'00:00','23:59')""",
                        (uuid4(), calendar_id, weekday),
                    )
                cursor.execute(
                    """UPDATE picho_support_ticket_sla
                       SET business_calendar_id=%s,
                           first_response_due_at=NOW()+INTERVAL '10 minutes',
                           resolution_due_at=NOW()+INTERVAL '2 hours'
                       WHERE ticket_id=%s""",
                    (calendar_id, ticket_id),
                )
                cursor.execute(
                    """INSERT INTO picho_support_sla_escalation_rules
                       (id,priority,metric,trigger_type,threshold_business_minutes,escalation_level)
                       VALUES (%s,'urgent','response','before_deadline',15,1),
                              (%s,'urgent','response','after_breach',10,2)""",
                    (warning_rule, escalation_rule),
                )

        self.assertEqual(process_due_breaches(), 1)
        self.assertEqual(process_due_breaches(), 0)
        with psycopg.connect(
            host=os.getenv("PGHOST", "127.0.0.1"),
            port=int(os.getenv("PGPORT", "5432")),
            dbname=os.getenv("PGDATABASE", "picho"),
            user=os.getenv("PGUSER", "picho"),
            password=os.getenv("PGPASSWORD", ""),
        ) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """UPDATE picho_support_ticket_sla
                       SET first_response_due_at=NOW()-INTERVAL '15 minutes'
                       WHERE ticket_id=%s""",
                    (ticket_id,),
                )

        # The monitor now records the breach and the configured post-breach tier.
        self.assertEqual(process_due_breaches(), 2)
        self.assertEqual(process_due_breaches(), 0)
        with psycopg.connect(
            host=os.getenv("PGHOST", "127.0.0.1"),
            port=int(os.getenv("PGPORT", "5432")),
            dbname=os.getenv("PGDATABASE", "picho"),
            user=os.getenv("PGUSER", "picho"),
            password=os.getenv("PGPASSWORD", ""),
        ) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """SELECT event_type,recipient_kind FROM picho_notification_outbox
                       WHERE ticket_id=%s AND event_type IN
                         ('sla_response_warning','sla_response_breached','sla_response_escalated')
                       ORDER BY event_type""",
                    (ticket_id,),
                )
                events = cursor.fetchall()
                cursor.execute(
                    """SELECT event_type FROM picho_support_sla_audit_events
                       WHERE ticket_id=%s AND event_type IN
                         ('response_warning','response_breached','response_escalated')
                       ORDER BY event_type""",
                    (ticket_id,),
                )
                audits = cursor.fetchall()
                cursor.execute(
                    "DELETE FROM picho_support_sla_escalation_rules WHERE id IN (%s,%s)",
                    (warning_rule, escalation_rule),
                )
        self.assertEqual(events, [
            ("sla_response_breached", "support"),
            ("sla_response_escalated", "support"),
            ("sla_response_warning", "support"),
        ])
        self.assertEqual(audits, [
            ("response_breached",),
            ("response_escalated",),
            ("response_warning",),
        ])


    def test_sla_dashboard_buckets_compliance_and_audit_history(self):
        approaching = create_ticket(
            self.tenant_a, "sla-near@example.test", "Approaching SLA",
            "technical", "high", "Dashboard approaching test.",
        )
        breached = create_ticket(
            self.tenant_a, "sla-late@example.test", "Breached SLA",
            "technical", "urgent", "Dashboard breached test.",
        )
        completed = create_ticket(
            self.tenant_a, "sla-done@example.test", "Completed SLA",
            "technical", "normal", "Dashboard completed test.",
        )
        approaching_id = UUID(approaching["id"])
        breached_id = UUID(breached["id"])
        completed_id = UUID(completed["id"])

        with psycopg.connect(
            host=os.getenv("PGHOST", "127.0.0.1"),
            port=int(os.getenv("PGPORT", "5432")),
            dbname=os.getenv("PGDATABASE", "picho"),
            user=os.getenv("PGUSER", "picho"),
            password=os.getenv("PGPASSWORD", ""),
        ) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """UPDATE picho_support_ticket_sla
                       SET first_response_due_at=NOW()+INTERVAL '30 minutes',
                           resolution_due_at=NOW()+INTERVAL '4 hours',
                           first_responded_at=NULL,resolved_at=NULL,state='active'
                       WHERE ticket_id=%s""", (approaching_id,),
                )
                cursor.execute(
                    """UPDATE picho_support_ticket_sla
                       SET first_response_due_at=NOW()-INTERVAL '5 minutes',
                           resolution_due_at=NOW()+INTERVAL '2 hours',
                           first_responded_at=NULL,resolved_at=NULL,state='active'
                       WHERE ticket_id=%s""", (breached_id,),
                )
                cursor.execute(
                    """UPDATE picho_support_ticket_sla
                       SET started_at=NOW()-INTERVAL '3 hours',
                           first_response_due_at=NOW()-INTERVAL '2 hours',
                           resolution_due_at=NOW()-INTERVAL '1 hour',
                           first_responded_at=NOW()-INTERVAL '90 minutes',
                           resolved_at=NOW()-INTERVAL '30 minutes',state='completed'
                       WHERE ticket_id=%s""", (completed_id,),
                )
                cursor.execute(
                    """UPDATE picho_support_ticket_sla
                       SET response_breached_at=NOW()-INTERVAL '1 minute'
                       WHERE ticket_id=%s""",
                    (breached_id,),
                )
                cursor.execute(
                    """UPDATE picho_support_tickets SET status='resolved'
                       WHERE id=%s""",
                    (completed_id,),
                )
                cursor.execute(
                    """INSERT INTO picho_support_sla_audit_events
                       (id,ticket_id,event_type,actor_role,actor_identifier,details)
                       VALUES (%s,%s,'response_breached','system','sla-monitor',
                               '{"deadline":"2026-12-23T00:00:00+00:00"}'::jsonb)""",
                    (uuid4(), breached_id),
                )

        summary = sla_dashboard_summary(approaching_minutes=60)
        self.assertGreaterEqual(summary["approaching"], 1)
        self.assertGreaterEqual(summary["breached"], 1)
        self.assertGreaterEqual(summary["completed"], 1)
        self.assertGreaterEqual(summary["response_compliance_percent"], 0)

        approaching_rows = list_sla_tickets(
            bucket="approaching", approaching_minutes=60)
        self.assertIn(str(approaching_id), [row["ticket_id"] for row in approaching_rows])
        breached_rows = list_sla_tickets(bucket="breached")
        self.assertIn(str(breached_id), [row["ticket_id"] for row in breached_rows])
        completed_rows = list_sla_tickets(bucket="completed")
        self.assertIn(str(completed_id), [row["ticket_id"] for row in completed_rows])

        audit = sla_ticket_audit(breached_id)
        self.assertTrue(any(event["event_type"] == "response_breached" for event in audit))
        self.assertNotIn("body", audit[0])

if __name__ == "__main__":
    unittest.main()
