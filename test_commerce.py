"""Run: backend/.venv/Scripts/python.exe -m unittest discover -s backend -p test_commerce.py -v

Uses a temporary ledger and a mocked payment provider. No external payments or messages.
"""
import hashlib
import asyncio
import hmac
import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

import commerce
import main
from config import Settings
from database import _InMemoryDatabase, db_manager


class OfficeFlowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = Settings(_env_file=None, ENABLE_ORDER_WORKERS=False, OFFICE_ADMIN_TOKEN="a-secure-test-token-with-32-characters", COMMERCE_DB_PATH=str(Path(self.tmp.name)/"ledger.sqlite3"), PAYMENT_MODE="live", COMMERCE_PERSISTENT_DISK=True,
                            RAZORPAY_KEY_ID="rzp_live_fixture", RAZORPAY_KEY_SECRET="fixture-secret", RAZORPAY_WEBHOOK_SECRET="fixture-webhook")
        async def connect():
            db_manager.db = _InMemoryDatabase()
        self.patches = [patch.object(commerce, "get_settings", return_value=self.cfg), patch.object(main, "get_settings", return_value=self.cfg),
                        patch.object(db_manager, "connect", side_effect=connect), patch.object(commerce, "razorpay", side_effect=self.provider)]
        for p in self.patches: p.start()
        self.provider_orders = {}
        self.provider_payments = {}
        self.provider_refunds = {}
        self.client = TestClient(main.app)
        self.client.__enter__()
        self.auth = {"Authorization": "Bearer " + self.cfg.OFFICE_ADMIN_TOKEN}

    def tearDown(self):
        self.client.__exit__(None, None, None)
        for p in reversed(self.patches): p.stop()
        self.tmp.cleanup()

    async def provider(self, method, path, payload=None):
        if method == "POST" and path == "orders":
            oid = "order_" + str(len(self.provider_orders)+1)
            self.provider_orders[oid] = {**payload, "id": oid}
            return self.provider_orders[oid]
        if path.startswith("orders/"): return self.provider_orders[path.split('/')[1]]
        if path.startswith("payments/"): return self.provider_payments[path.split('/')[1]]
        if path.startswith("refunds/"): return self.provider_refunds[path.split('/')[1]]
        raise AssertionError(path)

    def request(self, path, body=None, status=200, admin=True):
        res = self.client.post(path, json=body or {}, headers=self.auth if admin else {})
        self.assertEqual(res.status_code, status, res.text)
        return res.json()

    def order(self):
        data = self.request('/api/office/orders', {"customer_name":"Customer", "customer_email":"client@example.com", "business_name":"Local Studio", "contact_email":"hello@example.com",
                                                  "brief":"We provide photography and portraits. Contact us for bookings.", "price_paise":500000, "deposit_paise":250000})
        return data['order']['id'], data['portal_token']

    def state(self):
        res = self.client.get('/api/office', headers=self.auth)
        self.assertEqual(res.status_code, 200, res.text)
        return res.json()

    def pay(self, token, payment_id):
        co = self.request(f'/api/public/orders/{token}/checkout', admin=False)
        payment = {"id":payment_id, "order_id":co['order_id'], "status":"captured", "amount":co['amount'], "currency":"INR"}
        self.provider_payments[payment_id] = payment
        sig = hmac.new(self.cfg.RAZORPAY_KEY_SECRET.encode(), f"{co['order_id']}|{payment_id}".encode(), hashlib.sha256).hexdigest()
        self.request(f'/api/public/orders/{token}/verify', {"razorpay_order_id":co['order_id'], "razorpay_payment_id":payment_id,"razorpay_signature":sig}, admin=False)
        return payment

    def webhook(self, event, status=200):
        raw = json.dumps(event).encode()
        sig = hmac.new(self.cfg.RAZORPAY_WEBHOOK_SECRET.encode(), raw, hashlib.sha256).hexdigest()
        response = self.client.post('/api/webhooks/razorpay', content=raw, headers={"x-razorpay-signature":sig})
        self.assertEqual(response.status_code, status, response.text)

    def funded(self):
        oid, tok = self.order()
        self.request(f'/api/public/orders/{tok}/accept', admin=False)
        self.pay(tok, 'pay_deposit')
        return oid, tok

    def work(self, oid):
        for _ in range(6):
            self.request(f'/api/office/orders/{oid}/run')

    def approve(self, oid):
        self.request(f'/api/office/orders/{oid}/review', {"approved":True,"notes":"Checked browser, responsive layout, keyboard and email CTA.","preview_url":"https://preview.example.com", "browser_checked":True,"rights_confirmed":True})

    def test_full_order_payment_tasks_qa_delivery_and_persistence(self):
        oid, tok = self.order()
        self.request(f'/api/office/orders/{oid}/run', status=409)
        self.request(f'/api/public/orders/{tok}/checkout', status=409, admin=False)
        self.request(f'/api/public/orders/{tok}/accept', admin=False)
        self.pay(tok, 'pay_deposit')
        self.request(f'/api/public/orders/{tok}/checkout', status=409, admin=False)
        self.request(f'/api/office/orders/{oid}/deliver', {"url":"https://example.com"}, status=409)
        self.work(oid)
        current = self.state()['orders'][0]
        self.assertEqual(current['status'], 'awaiting_qa')
        self.assertTrue(all(t['status']=='done' and t['output'] for t in current['tasks']))
        self.assertTrue(current['tasks'][4]['output']['static_passed'])
        owner_zip = self.client.get(f'/api/office/orders/{oid}/download', headers=self.auth)
        self.assertEqual(owner_zip.status_code, 200)
        with zipfile.ZipFile(io.BytesIO(owner_zip.content)) as archive:
            self.assertIn('mailto:hello@example.com', archive.read('index.html').decode())
        self.assertEqual(self.client.get(f'/api/public/orders/{tok}/download').status_code, 403)
        self.approve(oid)
        self.request(f'/api/office/orders/{oid}/deliver', {"url":"https://example.com"}, status=409)
        self.pay(tok, 'pay_balance')
        self.request(f'/api/office/orders/{oid}/cost', {"amount_paise":10000})
        self.request(f'/api/office/orders/{oid}/deliver', {"url":"https://example.com"})
        self.assertEqual(self.client.get(f'/api/public/orders/{tok}/download').status_code, 200)
        self.request(f'/api/public/orders/{tok}/complete', admin=False)
        self.assertEqual(self.state()['orders'][0]['status'], 'completed')
        self.assertEqual(self.state()['stats']['net_collections_paise'], 500000)
        self.assertEqual(self.state()['stats']['contribution_paise'], 490000)
        self.assertEqual(self.state()['stats']['mrr_paise'], 0)
        # Every state read reopens SQLite: completed work survives new connections.
        with commerce.transaction() as con:
            self.assertEqual(commerce.load(con,oid)['status'], 'completed')
        public = self.client.get(f'/api/public/orders/{tok}').json()['order']
        self.assertNotIn('tasks', public)
        self.assertNotIn('cost_paise', public)

    def test_owner_auth_and_private_customer_isolation(self):
        self.assertEqual(self.client.get('/api/state').status_code, 401)
        self.request('/api/office/orders', status=401, admin=False)
        self.assertEqual(self.client.get('/api/office', headers={"Authorization":"Bearer wrong"}).status_code, 401)
        oid, tok = self.order()
        self.assertEqual(self.client.get('/api/public/orders/not-valid').status_code, 404)
        self.assertEqual(self.client.get(f'/api/office/orders/{oid}/download').status_code, 401)
        self.assertEqual(self.client.get('/health').status_code, 200)
        with self.assertRaises(WebSocketDisconnect):
            with self.client.websocket_connect('/ws/office'):
                pass

    def test_duplicate_capture_refund_and_real_revenue_stats(self):
        oid, tok = self.funded()
        payment = self.provider_payments['pay_deposit']
        event = {"event":"payment.captured", "payload":{"payment":{"entity":payment}}}
        self.webhook(event); self.webhook(event)
        self.assertEqual(self.state()['stats']['gross_paise'], 250000)
        refund = {"id":"rfnd_one","payment_id":"pay_deposit","amount":50000,"status":"processed"}
        self.provider_refunds['rfnd_one'] = refund
        self.webhook({"event":"refund.processed","payload":{"refund":{"entity":refund}}})
        self.webhook({"event":"refund.processed","payload":{"refund":{"entity":refund}}})
        self.assertEqual(self.state()['stats']['net_collections_paise'], 200000)
        self.request(f'/api/office/orders/{oid}/run', status=409)
        self.request('/api/webhooks/simulate-sale')
        self.assertEqual(self.state()['stats']['gross_paise'], 250000)
        old_stats = self.client.get('/api/state',headers=self.auth).json()['stats']
        self.assertEqual(old_stats['total_revenue_inr'], 2000)
        self.assertEqual(old_stats['demo_revenue_inr'], 399)
        self.assertEqual(old_stats['mrr_inr'], 0)

    def test_tampering_uncaptured_and_cross_order_payments(self):
        oid, tok = self.order()
        self.request(f'/api/public/orders/{tok}/accept', admin=False)
        co = self.request(f'/api/public/orders/{tok}/checkout', admin=False)
        # Repeated checkout returns the existing order rather than creating a duplicate.
        repeated = self.request(f'/api/public/orders/{tok}/checkout', admin=False)
        self.assertEqual(co['order_id'], repeated['order_id'])
        self.assertEqual(len(self.provider_orders), 1)
        body = {"razorpay_order_id":co['order_id'], "razorpay_payment_id":"pay_forged", "razorpay_signature":"0"*64}
        self.request(f'/api/public/orders/{tok}/verify', body, status=401, admin=False)
        _, other = self.order()
        self.request(f'/api/public/orders/{other}/verify', body, status=404, admin=False)
        sig = hmac.new(self.cfg.RAZORPAY_KEY_SECRET.encode(), f"{co['order_id']}|pay_forged".encode(),hashlib.sha256).hexdigest()
        body['razorpay_signature'] = sig
        self.provider_payments['pay_forged'] = {"id":"pay_forged","order_id":co['order_id'],"status":"authorized","amount":co['amount'],"currency":"INR"}
        self.request(f'/api/public/orders/{tok}/verify', body, status=409, admin=False)
        self.provider_payments['pay_forged'].update(status='captured', amount=1)
        self.request(f'/api/public/orders/{tok}/verify', body, status=409, admin=False)
        self.assertEqual(self.state()['stats']['gross_paise'], 0)
        self.assertEqual(self.client.post('/api/webhooks/razorpay',content=b'{}',headers={'x-razorpay-signature':'fake'}).status_code,401)
        self.request('/api/webhooks/revenue', {"amount_inr":100000}, status=410)

    def test_test_money_and_costs_never_count_as_live_earnings(self):
        self.cfg.PAYMENT_MODE = 'test'; self.cfg.RAZORPAY_KEY_ID = 'rzp_test_fixture'
        oid, tok = self.funded()
        self.request(f'/api/office/orders/{oid}/cost', {"amount_paise":5000})
        self.assertEqual(self.state()['orders'][0]['paid_paise'], 250000)
        self.assertEqual(self.state()['stats']['gross_paise'], 0)
        self.assertEqual(self.state()['stats']['cost_paise'], 0)
        self.cfg.PAYMENT_MODE = 'live'; self.cfg.RAZORPAY_KEY_ID = 'rzp_live_fixture'
        self.request(f'/api/public/orders/{tok}/checkout', status=409, admin=False)
        self.assertEqual(self.state()['orders'][0]['paid_paise'], 250000)

    def test_qa_revision_and_escaped_customer_content(self):
        oid, tok = self.funded()
        self.work(oid)
        body = {"approved":True,"notes":"A review note long enough", "preview_url":"https://preview.example.com", "browser_checked":False, "rights_confirmed":True}
        self.request(f'/api/office/orders/{oid}/review', body, status=409)
        body['approved'] = False
        self.request(f'/api/office/orders/{oid}/review', body)
        self.request(f'/api/office/orders/{oid}/revise', {"brief":"<script>alert('unsafe')</script> We provide photography."})
        self.work(oid)
        page = self.state()['orders'][0]['tasks'][3]['output']['files']['index.html']
        self.assertNotIn('<script>',page)
        self.assertIn('&lt;script&gt;',page)
        self.assertFalse(self.state()['orders'][0]['qa_approved'])

    def test_live_checkout_requires_persistent_disk_and_matching_keys(self):
        oid, tok = self.order()
        self.request(f'/api/public/orders/{tok}/accept', admin=False)
        self.cfg.COMMERCE_PERSISTENT_DISK = False
        self.request(f'/api/public/orders/{tok}/checkout', status=503, admin=False)
        self.cfg.COMMERCE_PERSISTENT_DISK = True
        self.cfg.RAZORPAY_KEY_ID = 'rzp_test_fixture'
        self.request(f'/api/public/orders/{tok}/checkout', status=503, admin=False)

    def test_automatic_worker_and_pause_resume(self):
        oid, tok = self.funded()
        self.request(f'/api/office/orders/{oid}/toggle')
        self.request(f'/api/office/orders/{oid}/run', status=409)
        self.request(f'/api/office/orders/{oid}/toggle')
        async def single_tick(_):
            raise asyncio.CancelledError
        # Stop after one queue tick; verifies work happens without an owner Run click.
        with patch.object(commerce.asyncio, 'sleep', side_effect=single_tick):
            with self.assertRaises(asyncio.CancelledError):
                asyncio.run(commerce.order_worker())
        self.assertEqual(self.state()['orders'][0]['tasks'][0]['status'],'done')
        self.request(f'/api/office/orders/{oid}/work')
        self.assertEqual(self.state()['orders'][0]['status'],'awaiting_qa')

    def test_customer_link_rotation_and_checkout_recovery(self):
        oid,tok = self.order()
        rotated = self.request(f'/api/office/orders/{oid}/customer-link')['portal_token']
        self.assertEqual(self.client.get(f'/api/public/orders/{tok}').status_code,404)
        tok = rotated
        self.request(f'/api/public/orders/{tok}/accept',admin=False)
        with commerce.transaction() as con:
            con.execute("INSERT INTO office_payments VALUES(?,?,?,?,?,?,NULL)",('interrupted',oid,'creating_interrupted',250000,'live','creating'))
        self.request(f'/api/public/orders/{tok}/checkout',status=409,admin=False)
        self.provider_orders['order_recovered'] = {'id':'order_recovered','receipt':'interrupted','amount':250000,'currency':'INR'}
        self.request('/api/office/checkouts/interrupted/recover',{'provider_order_id':'order_recovered'})
        co = self.request(f'/api/public/orders/{tok}/checkout',admin=False)
        self.assertEqual(co['order_id'],'order_recovered')

    def test_refund_blocks_delivered_download_and_rejected_qa(self):
        oid,tok = self.funded()
        self.work(oid); self.approve(oid); self.pay(tok,'pay_balance')
        self.request(f'/api/office/orders/{oid}/deliver',{'url':'https://example.com'})
        refund = {'id':'rfnd_full','payment_id':'pay_balance','amount':250000,'status':'processed'}
        self.provider_refunds['rfnd_full'] = refund
        self.webhook({'event':'refund.processed','payload':{'refund':{'entity':refund}}})
        self.assertEqual(self.client.get(f'/api/public/orders/{tok}/download').status_code,403)
        self.request(f'/api/public/orders/{tok}/complete',status=409,admin=False)


if __name__ == '__main__':
    unittest.main()
