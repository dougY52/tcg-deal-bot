"""Read-only catalogue and selected seller checks for duo."""
import json
import re
import math
from urllib.parse import urljoin, urlsplit
from .web_sources import Document, normalized, structured_products, same_site, money, source_error
from .checkout import text, controls, label
from .rules import language, gtin_key
from .product_types import product_kind


def evidence_language(row, shop):
    """Only explicit variant language or a reviewed exact identifier, never site locale."""
    lang = language(row)
    # Description must repeat this exact product name followed by an explicit language.
    if lang=='UNKNOWN':
        desc=row.get('description','')
        match=re.match(re.escape(row['title'])+r'\s*\((Deutsch|German|Englisch|English)\)',desc,re.I)
        if match:
            row['variant']='DE' if match[1].lower() in ('deutsch','german') else 'EN'
            lang=language(row)
    if lang == 'UNKNOWN':
        evidence = shop.get('product_evidence', {}).get(str(row.get('product_id', '')))
        evidence = evidence or shop.get('_gtin_evidence', {}).get(gtin_key(row.get('gtin', '')))
        if evidence and re.search(evidence['title_pattern'], row['title'], re.I):
            row['variant'] = evidence['language']
            row['language_evidence'] = evidence['url']
    return row


def relevant(title):
    return bool(re.search(r'pok[eé]mon|\bpok\b|dragon.?ball|one.?piece', title, re.I) and
                product_kind(title) in ('display','bundle','etb','box','collection','tin','mini_tin','deck_set','blister','tin_display') and
                not re.search(r'sleeves?|deck.?box|tonie|funko|lego|playmat(?![ -]*(?:kollektion|collection))',title,re.I))


class QwikDocument(Document):
    """Decode only serialized data/text references; never evaluate page JavaScript."""
    def __init__(self,body):
        self.text_refs={};self.active_text=None;super().__init__(body)
    def handle_comment(self,value):
        self.active_text=value[2:] if re.fullmatch(r't=[a-z0-9]+',value) else None
        if self.active_text:self.text_refs[self.active_text]=''
    def handle_data(self,value):
        if self.active_text:self.text_refs[self.active_text]+=value
        super().handle_data(value)


def duo_rows(shop,body,url):
    doc=QwikDocument(body)
    try:
        state=json.loads(next(n.text() for n in doc.root.walk() if n.attrs.get('type')=='qwik/json'))
        objs=state['objs']
        def ref(value,depth=0):
            if depth>8 or not isinstance(value,str):raise ValueError('Invalid Qwik reference')
            if value.startswith('*'):return doc.text_refs[value[1:]]
            key=value.rstrip('!')
            if not re.fullmatch('[0-9a-z]+',key):raise ValueError('Invalid Qwik reference')
            result=objs[int(key,36)]
            return ref(result[1:],depth+1) if isinstance(result,str) and result.startswith('\x12') else result
        products=structured_products(doc)
        if len(products)!=1:return [],'AMBIGUOUS_VARIANT'
        p=products[0];pid=str(p['sku']);offer=p['offers']
        if not isinstance(offer,dict) or offer.get('priceCurrency')!='EUR':return [],'CURRENCY_UNCONFIRMED'
        if urlsplit(offer.get('url','')).path!=urlsplit(url).path:return [],'AMBIGUOUS_VARIANT'
        selected={}
        active_controls={id(n) for n in controls(doc.root)}
        for button in doc.root.walk():
            if button.tag!='button' or '_add-product-to-cart-btn_' not in button.attrs.get('class','') or not re.search('in den warenkorb',text(button),re.I):continue
            for capture in state.get('refs',{}).get(button.attrs.get('q:id'), '').split():
                context=ref(capture)
                if not isinstance(context,dict) or 'selectedOffer' not in context:continue
                raw=ref(context['selectedOffer'])
                if not isinstance(raw,dict):continue
                actual={k:ref(v) for k,v in raw.items()}
                actual['_cart_enabled']=id(button) in active_controls
                selected[str(actual.get('id'))]=actual
        if len(selected)!=1:return [],'AMBIGUOUS_VARIANT'
        a=next(iter(selected.values()))
        if (a['productId']!=pid or label(a['title'])!=label(p['name']) or
            not urlsplit(url).path.rstrip('/').endswith('/'+a['urlId']) or
            money(a['price'])!=money(offer['price']) or not str(a['id']).endswith('-'+pid)):
            return [],'AMBIGUOUS_VARIANT'
        delivery=[]
        for pointer in a['shipping']:
            raw=ref(pointer);s={k:ref(v) for k,v in raw.items()}
            if s.get('countryCode')=='DE' and s.get('currency')=='EUR' and s.get('selfPickup') is False and s.get('default') is True:delivery.append(s)
        if len(delivery)!=1:return [],'DELIVERY_UNCONFIRMED'
        status=str(offer.get('availability','')).rsplit('/',1)[-1]
        qty=a['quantity'];available=type(qty) in (int,float) and math.isfinite(qty) and qty>0 and status=='InStock' and a['_cart_enabled']
        seller=a['legalName'];review=shop.get('seller_evidence',{}).get(seller,{})
        trusted=review.get('verified') is True and review.get('application_id')==a['application']
        row=normalized(shop,url,p['name'],a['price'],available,sku=a['id'],description=p.get('description',''),
            seller=seller,seller_id=a['application'],product_id=pid,seller_verified=trusted,
            retailer_identity='duo:'+a['application'],live_validated=True,variant_validated=True,
            add_to_cart_available=available,availability_status='in_stock' if available else 'out_of_stock',
            preorder=False,preorder_status=False,shipping_cost=str(delivery[0]['fee']),stock_quantity=qty,
            stock_text=f'{qty} Stück verfügbar',seller_evidence_url=review.get('url'),
            gtin=shop.get('product_evidence',{}).get(pid,{}).get('gtin',''))
        return [evidence_language(row,shop)],None
    except (KeyError,ValueError,TypeError,IndexError,StopIteration):return [],'AMBIGUOUS_VARIANT'


def live(o,shop,client,now):
    if shop['adapter'] != 'duo' or not same_site(o['url'],shop['base_url']):return None,'AMBIGUOUS_VARIANT'
    rows,error=duo_rows(shop,client.text(o['url']),o['url'])
    selected=[r for r in rows if (r['variant_id']==o['variant_id'] or (o.get('discovery_only') and r['product_id']==o.get('product_id'))) and (not o.get('seller_id') or r.get('seller_id')==o['seller_id'])]
    if len(selected)!=1:return None,error or 'AMBIGUOUS_VARIANT'
    row=selected[0]
    return row,'OUT_OF_STOCK' if row['available'] is False else None if row.get('add_to_cart_available') is True else 'NO_CHECKOUT'


def scan(shop,client):
    rows={};notes=[]
    catalogs=shop.get('catalog_urls',[])
    cursor=shop.get('_catalog_pages',{}).get('rotation',0)
    chosen=catalogs[cursor%len(catalogs)] if catalogs else None
    shop['_catalog_next_pages']={'rotation':cursor+1}
    for catalog in ([chosen] if chosen else []):
        try:
            body=client.text(catalog)
            doc=Document(body)
            for n in doc.root.walk():
                if n.tag=='a' and relevant(n.text()):
                    u=urljoin(catalog,n.attrs.get('href',''))
                    if same_site(u,shop['base_url']) and re.fullmatch(r'/offers/[a-zA-Z0-9-]+/',urlsplit(u).path):
                        match=re.search(r'-([A-Z0-9]{8})/$',urlsplit(u).path)
                        if match:
                            pid=match[1]
                            label_text=text(n).strip()
                            amount=re.search(r'([\d.,]+)\s*€\s*$',label_text)
                            if not amount:continue
                            row=normalized(shop,u,label_text[:amount.start()].strip(),amount[1],None,sku='discovery-'+pid,product_id=pid,seller_verified=False,discovery_only=True)
                            rows[row['key']]=evidence_language(row,shop)
        except Exception as exc:notes.append('catalog: '+source_error(exc))
    return list(rows.values()),notes
