import io, os, sys, tempfile, unittest, uuid, time
from pathlib import Path
from datetime import timedelta
from openpyxl import Workbook, load_workbook
from fastapi.testclient import TestClient
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import app as a
H={'X-Stokly-Request':'1'}
PW='StrongPass123!'
class StoklyTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); a.DB=Path(self.tmp.name)/'test.db'; a.RATE.clear(); a.PUBLIC_SIGNUP=True
        os.environ['STOKLY_ADMIN_EMAIL']='admin@test.com'; os.environ['STOKLY_ADMIN_PASSWORD']=PW; os.environ['STOKLY_RESET_TOKEN_IN_RESPONSE']='1'; os.environ['STOKLY_DISABLE_SCHEDULER']='1'
        self.c=TestClient(a.app); self.c.__enter__(); self.addCleanup(self.c.__exit__,None,None,None); self.addCleanup(self.tmp.cleanup)
        self.owner=self.c; self.staff=TestClient(a.app); self.other=TestClient(a.app); self.admin=TestClient(a.app)
        for c in [self.staff,self.other,self.admin]: self.addCleanup(c.close)
        self.signup(self.owner,'owner@test.com','Takeaway A'); self.signup(self.other,'other@test.com','Takeaway B')
        self.post(self.admin,'/login',{'email':'admin@test.com','password':PW})
    def post(self,c,path,d=None,code=200,method='POST'):
        r=c.request(method,'/api'+path,headers=H,json=d); self.assertEqual(r.status_code,code,r.text); return r.json()
    def get(self,c,path,code=200):
        r=c.get('/api'+path); self.assertEqual(r.status_code,code,r.text); return r.json()
    def signup(self,c,email,company): self.post(c,'/signup',{'name':'Patrão','company':company,'email':email,'password':PW})
    def item(self,name='Pão',sku='PAO',opening=10,cost=10,unit='un'):
        return self.post(self.owner,'/items',{'name':name,'sku':sku,'opening':opening,'cost':cost,'unit':unit,'minimum':2})['id']
    def prod(self,item,quantity=1,name='Hambúrguer'):
        return self.post(self.owner,'/products',{'name':name,'price':250,'recipe':[{'item_id':item,'quantity':quantity}]})['id']
    def stafflogin(self):
        self.post(self.owner,'/staff',{'name':'Operador','email':'staff@test.com','password':PW}); self.post(self.staff,'/login',{'email':'staff@test.com','password':PW})
    def sell(self,client,id,q=1,code=200,key=None): return self.post(client,'/sales',{'lines':[{'product_id':id,'quantity':q}],'payment':'M-Pesa','idempotency_key':key or uuid.uuid4().hex},code)
    def test_recipe_stock_margin_and_reversal(self):
        i=self.item(); p=self.prod(i,2); sale=self.sell(self.owner,p,3); self.assertEqual(self.get(self.owner,'/items')[0]['qty'],4000)
        d=self.get(self.owner,'/dashboard'); self.assertEqual(d['revenue'],75000); self.assertEqual(d['cogs'],6000)
        self.post(self.owner,f'/sales/{sale["id"]}/reverse'); self.assertEqual(self.get(self.owner,'/items')[0]['qty'],10000); self.assertEqual(self.get(self.owner,'/dashboard')['revenue'],0)
        self.post(self.owner,f'/sales/{sale["id"]}/reverse',code=409)
    def test_staff_permissions_and_redaction(self):
        i=self.item(); p=self.prod(i); self.stafflogin(); self.sell(self.staff,p)
        for path in ['/staff','/reports?start=2026-01-01&end=2026-12-31','/audit','/suppliers','/subscription','/excel/inventory','/admin/companies']:
            self.assertEqual(self.staff.get('/api'+path).status_code,403,path)
        self.assertNotIn('cost',self.get(self.staff,'/items')[0]); self.assertNotIn('recipe',self.get(self.staff,'/products')[0]); self.assertNotIn('cost',self.get(self.staff,'/sales')[0]); self.assertNotIn('cost',self.get(self.staff,'/sales')[0]['lines'][0]); self.assertNotIn('unit_cost',self.get(self.staff,'/movements')[0]); self.assertNotIn('revenue',self.get(self.staff,'/dashboard'))
        self.post(self.staff,'/movements',{'item_id':i,'kind':'count','quantity':100,'reason':'x'},403)
        self.post(self.staff,'/movements',{'item_id':i,'kind':'waste','quantity':1,'reason':'Estragado'})
        self.post(self.staff,'/items',{'name':'X','sku':'X'},403)
        self.sell(self.owner,p); self.assertEqual(len(self.get(self.staff,'/sales')),1)
    def test_tenant_isolation(self):
        i=self.item(); p=self.prod(i); self.assertEqual(self.get(self.other,'/items'),[]); self.assertEqual(self.get(self.other,'/products'),[])
        self.sell(self.other,p,code=404); self.post(self.other,'/movements',{'item_id':i,'kind':'waste','quantity':1,'reason':'x'},404)
        self.post(self.other,'/products',{'name':'Invasor','price':100,'recipe':[{'item_id':i,'quantity':1}]},404)
    def test_atomic_sale_and_insufficient_stock(self):
        i=self.item(opening=3); j=self.item('Carne','CARNE',opening=1); p=self.post(self.owner,'/products',{'name':'Combo','price':100,'recipe':[{'item_id':i,'quantity':1},{'item_id':j,'quantity':1}]})['id']; self.sell(self.owner,p,2,409)
        self.assertEqual({x['id']:x['qty'] for x in self.get(self.owner,'/items')},{i:3000,j:1000}); self.assertEqual(self.get(self.owner,'/sales'),[])
    def test_weighted_cost_count_waste(self):
        i=self.item(opening=10,cost=10); self.post(self.owner,'/movements',{'item_id':i,'kind':'purchase','quantity':10,'cost':20,'reason':'Compra'}); self.assertEqual(self.get(self.owner,'/items')[0]['cost'],1500)
        self.post(self.owner,'/movements',{'item_id':i,'kind':'count','quantity':16,'reason':'Contagem'}); self.post(self.owner,'/movements',{'item_id':i,'kind':'waste','quantity':2,'reason':'Perda'}); self.assertEqual(self.get(self.owner,'/items')[0]['qty'],14000); self.assertEqual(self.get(self.owner,'/dashboard')['waste'],3000)
    def test_expired_lots_and_rollback(self):
        i=self.item(opening=0); p=self.prod(i); self.post(self.owner,'/movements',{'item_id':i,'kind':'purchase','quantity':4,'cost':10,'reason':'Compra','expiry':a.nowdate().isoformat()}); self.assertEqual(len(self.get(self.owner,'/dashboard')['expiring']),1)
        with a.db(True) as c: c.execute('UPDATE lots SET expiry=? WHERE item_id=?',((a.nowdate()-timedelta(days=1)).isoformat(),i))
        self.sell(self.owner,p,1,409); self.assertEqual(self.get(self.owner,'/items')[0]['qty'],4000); self.assertEqual(self.get(self.owner,'/sales'),[])
        self.post(self.owner,'/movements',{'item_id':i,'kind':'purchase','quantity':2,'cost':10,'reason':'Compra'}); sale=self.sell(self.owner,p,2); self.post(self.owner,f'/sales/{sale["id"]}/reverse'); self.assertEqual(self.get(self.owner,'/items')[0]['qty'],6000)
    def test_excel_roundtrip_preview_and_atomic_import(self):
        w=Workbook(); ws=w.active; ws.append(a.HEADERS); ws.append(['AGUA','Água','Bebida','un',3,15,24]); ws.append(['COLA','Cola','Bebida','un',2,20,12]); b=io.BytesIO(); w.save(b)
        for preview in ['true','false']:
            r=self.owner.post('/api/excel/import?preview='+preview,headers=H,files={'file':('stock.xlsx',b.getvalue())}); self.assertEqual(r.status_code,200,r.text); self.assertEqual(r.json()['created'],2)
            self.assertEqual(len(self.get(self.owner,'/items')),0 if preview=='true' else 2)
        r=self.owner.get('/api/excel/inventory'); self.assertEqual(r.status_code,200); self.assertEqual(load_workbook(io.BytesIO(r.content)).active.max_row,3)
        r=self.owner.post('/api/excel/import?preview=false',headers=H,files={'file':('stock.xlsx',b.getvalue())}); self.assertEqual(r.status_code,400); self.assertEqual(len(self.get(self.owner,'/items')),2)
    def test_admin_subscription_and_session_revocation(self):
        cid=self.get(self.admin,'/admin/companies')[1]['id']; self.post(self.admin,f'/admin/companies/{cid}',{'status':'suspended'},method='PATCH'); self.get(self.owner,'/items',402); self.get(self.owner,'/subscription')
        self.post(self.admin,f'/admin/companies/{cid}/payment',{'amount':1000,'months':1,'reference':'MPESA-123'}); self.get(self.owner,'/items'); self.post(self.admin,f'/admin/companies/{cid}/payment',{'amount':1000,'months':1,'reference':'MPESA-123'},409)
        self.stafflogin(); staff=self.get(self.owner,'/staff')[0]; self.post(self.owner,f'/staff/{staff["id"]}',{'active':False},method='PATCH'); self.get(self.staff,'/items',401)
    def test_security_headers_csrf_and_auth(self):
        r=self.owner.post('/api/items',json={'name':'X','sku':'X'}); self.assertEqual(r.status_code,403)
        r=self.owner.post('/api/items',headers=H|{'origin':'https://evil.test'},json={'name':'X','sku':'X'}); self.assertEqual(r.status_code,403)
        self.assertIn('frame-ancestors',self.owner.get('/').headers['content-security-policy']); self.assertEqual(TestClient(a.app).get('/api/items').status_code,401)
    def test_reports_and_excel_permissions(self):
        i=self.item(); p=self.prod(i); self.sell(self.owner,p,2); d=a.nowdate().isoformat(); report=self.get(self.owner,f'/reports?start={d}&end={d}'); self.assertEqual(report['margin'],48000); self.assertEqual(report['consumption'][0]['quantity'],2000)
        r=self.owner.get(f'/api/excel/report?start={d}&end={d}'); self.assertEqual(r.status_code,200); self.assertEqual(len(load_workbook(io.BytesIO(r.content)).sheetnames),4)
    def test_archive_constraints_and_staff_limit(self):
        i=self.item(); self.prod(i); self.post(self.owner,f'/items/{i}',{'active':False},400,method='PATCH'); self.stafflogin(); self.post(self.owner,'/staff',{'name':'Segundo','email':'staff2@test.com','password':PW}); self.post(self.owner,'/staff',{'name':'Terceiro','email':'staff3@test.com','password':PW},409)
    def test_invalid_values_and_cross_tenant_supplier(self):
        i=self.item(); self.post(self.owner,'/movements',{'item_id':i,'kind':'purchase','quantity':0,'reason':'x','cost':3},400); s=self.post(self.other,'/suppliers',{'name':'Fornecedor'})['id']; self.post(self.owner,'/movements',{'item_id':i,'kind':'purchase','quantity':1,'reason':'x','cost':3,'supplier_id':s},404)
    def test_idempotency_prevents_duplicate_sales(self):
        i=self.item(opening=10); p=self.prod(i); key=uuid.uuid4().hex
        first=self.sell(self.owner,p,2,key=key); second=self.sell(self.owner,p,2,key=key)
        self.assertEqual(first['id'],second['id']); self.assertTrue(second['duplicate'])
        self.assertEqual(len(self.get(self.owner,'/sales')),1); self.assertEqual(self.get(self.owner,'/items')[0]['qty'],8000)
    def test_partial_return_restores_stock_and_nets_reports(self):
        i=self.item(opening=10,cost=10); p=self.prod(i); sale=self.sell(self.owner,p,3)
        sl=self.get(self.owner,'/sales')[0]['lines'][0]
        result=self.post(self.owner,f'/sales/{sale["id"]}/return',{'lines':[{'sale_line_id':sl['id'],'quantity':1}],'reason':'Cliente devolveu um hambúrguer'})
        self.assertTrue(result['ok']); self.assertEqual(self.get(self.owner,'/items')[0]['qty'],7000)

        s=self.get(self.owner,'/sales')[0]; self.assertEqual(s['returned_total'],25000); self.assertEqual(s['net_total'],50000)
        d=self.get(self.owner,f'/reports?start={a.nowdate()}&end={a.nowdate()}'); self.assertEqual(d['revenue'],50000); self.assertEqual(d['cogs'],3000)
        self.post(self.owner,f'/sales/{sale["id"]}/return',{'lines':[{'sale_line_id':sl['id'],'quantity':3}],'reason':'Excesso'},409)
    def test_full_refund_without_restock_keeps_cost_of_goods(self):
        i=self.item(opening=10,cost=10); p=self.prod(i); sale=self.sell(self.owner,p,1); sl=self.get(self.owner,'/sales')[0]['lines'][0]
        self.post(self.owner,f'/sales/{sale["id"]}/return',{'lines':[{'sale_line_id':sl['id'],'quantity':1}],'reason':'Reembolso sem reposição'})
        s=self.get(self.owner,'/sales')[0]; self.assertFalse(s['reversed']); self.assertEqual(s['net_total'],0)
        d=self.get(self.owner,f'/reports?start={a.nowdate()}&end={a.nowdate()}'); self.assertEqual(d['revenue'],0); self.assertEqual(d['cogs'],1000)
        self.assertEqual(self.get(self.owner,'/items')[0]['qty'],9000)
    def test_partial_return_restock_is_explicit(self):
        i=self.item(opening=10); p=self.prod(i); sale=self.sell(self.owner,p,2); sl=self.get(self.owner,'/sales')[0]['lines'][0]
        self.post(self.owner,f'/sales/{sale["id"]}/return',{'lines':[{'sale_line_id':sl['id'],'quantity':1}],'reason':'Devolução revendável','restock':True})
        self.assertEqual(self.get(self.owner,'/items')[0]['qty'],9000)
    def test_unit_conversion_kg_g_and_purchase_cost(self):
        i=self.item(name='Carne',sku='CARNE',opening=0,cost=0,unit='kg')
        self.post(self.owner,'/movements',{'item_id':i,'kind':'purchase','quantity':500,'unit':'g','cost':0.1,'reason':'Compra 500g'})
        item=self.get(self.owner,'/items')[0]; self.assertEqual(item['qty'],500); self.assertEqual(item['cost'],10000)
        p=self.post(self.owner,'/products',{'name':'Mini burger','price':100,'recipe':[{'item_id':i,'quantity':150,'unit':'g'}]})['id']
        self.sell(self.owner,p,1); self.assertEqual(self.get(self.owner,'/items')[0]['qty'],350)
    def test_password_recovery_invalidates_sessions(self):
        response=self.post(self.owner,'/password-reset/request',{'email':'owner@test.com'})
        token=response['development_token']; self.post(self.owner,'/password-reset/complete',{'token':token,'password':'NewStrongPass456!'})
        self.get(self.owner,'/items',401)
        self.post(self.owner,'/login',{'email':'owner@test.com','password':'NewStrongPass456!'})
        self.get(self.owner,'/items')
        self.post(self.owner,'/password-reset/complete',{'token':token,'password':'AnotherStrongPass789!'},400)
    def test_idle_session_expires(self):
        with a.db(True) as c: c.execute('UPDATE sessions SET last_seen=?',(int(time.time())-a.SESSION_IDLE-5,))
        self.get(self.owner,'/items',401)
    def test_activity_log_records_user_actions(self):
        i=self.item(); p=self.prod(i); self.sell(self.owner,p)
        actions=[x['action'] for x in self.get(self.owner,'/audit')]
        self.assertIn('auth.login',actions); self.assertIn('artigo.criado',actions); self.assertIn('venda.criada',actions)
    def test_grace_period_then_automatic_suspension(self):
        with a.db(True) as c: c.execute('UPDATE companies SET until_date=?,status=\'active\' WHERE name=?',((a.nowdate()-timedelta(days=3)).isoformat(),'Takeaway A'))
        self.get(self.owner,'/items')
        with a.db(True) as c: c.execute('UPDATE companies SET until_date=?,status=\'active\' WHERE name=?',((a.nowdate()-timedelta(days=a.GRACE_DAYS+1)).isoformat(),'Takeaway A'))
        self.get(self.owner,'/items',402)
        self.assertEqual(self.get(self.owner,'/me')['status'],'suspended')
    def test_employee_cannot_return_sale_or_see_financial_endpoints(self):
        i=self.item(); p=self.prod(i); sale=self.sell(self.owner,p); self.stafflogin()
        sl=self.get(self.owner,'/sales')[0]['lines'][0]
        self.post(self.staff,f'/sales/{sale["id"]}/return',{'lines':[{'sale_line_id':sl['id'],'quantity':1}],'reason':'test'},403)
        self.get(self.staff,'/reports?start=2026-01-01&end=2026-12-31',403)
        self.get(self.staff,'/excel/template',403)
    def test_excel_preview_identifies_duplicate_and_invalid_rows(self):
        w=Workbook(); ws=w.active; ws.append(a.HEADERS)
        ws.append(['A','Água','Bebida','un',2,10,5]); ws.append(['A','Duplicado','Bebida','un',2,10,0]); ws.append(['B','Carne','Bebida','wrong',2,10,5])
        b=io.BytesIO(); w.save(b)
        r=self.owner.post('/api/excel/import?preview=true',headers=H,files={'file':('stock.xlsx',b.getvalue())})
        self.assertEqual(r.status_code,200); d=r.json(); self.assertEqual(d['created'],1); self.assertEqual(d['duplicates'],1); self.assertEqual(d['invalid'],1)
        self.assertEqual(len(self.get(self.owner,'/items')),0)
    def test_postgres_sql_translation(self):
        conn=object.__new__(a.PgConnection)
        sql=conn._sql("SELECT date(created_at,'+2 hours') d,substr(datetime(created_at,'+2 hours'),1,7) m FROM sales WHERE id=?")
        self.assertIn("(created_at AT TIME ZONE 'Africa/Maputo')::date",sql)
        self.assertIn("to_char((created_at AT TIME ZONE 'Africa/Maputo'),'YYYY-MM')",sql)
        self.assertIn('id=%s',sql)

if __name__=='__main__': unittest.main()
