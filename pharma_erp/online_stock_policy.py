"""Pure, finite stock-UOM quantities and allocation/return ownership rules."""
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from collections import defaultdict
VERSION = 'online-stock-v0.9.3-r1'
STEP = Decimal('0.000001')
def qty(value):
    try:
        result = Decimal(str(value or 0))
        if not result.is_finite(): raise ValueError('Finite quantity required.')
        return result.quantize(STEP, rounding=ROUND_HALF_UP)
    except (InvalidOperation, TypeError) as exc: raise ValueError('Valid quantity required.') from exc
def positive(value):
    value = qty(value)
    if value <= 0: raise ValueError('Quantity must be positive.')
    return value
def stock_quantity(amount, factor):
    try:
        factor, amount = Decimal(str(factor)), Decimal(str(amount))
        if not factor.is_finite() or factor <= 0 or not amount.is_finite(): raise ValueError('Valid conversion required.')
        return qty(amount * factor)
    except (InvalidOperation, TypeError) as exc: raise ValueError('Valid conversion required.') from exc
def owner_ceiling(*, saleable, total_reserved, own_reserved, safety, transfer):
    return max(Decimal(0),qty(saleable)-max(Decimal(0),qty(total_reserved)-qty(own_reserved))-max(Decimal(0),qty(safety))-max(Decimal(0),qty(transfer)))
def allocate(required, sources):
    left = positive(required); result = []
    for source in sources:
        taken = min(left,max(Decimal(0),qty(source.get('available_qty'))))
        if taken > 0: result.append({**source,'stock_qty':str(taken)}); left -= taken
        if left <= 0: break
    if left > 0: raise ValueError('Insufficient eligible stock for full reservation.')
    return result
def cap_shared_locations(sources, limits):
    left = {k:max(Decimal(0),qty(v)) for k,v in limits.items()}; result=[]
    for value in sources:
        value=dict(value)
        if value.get('location'):
            key=(value['item_code'],value.get('batch_no') or '',value['location'])
            amount=min(max(Decimal(0),qty(value['available_qty'])),left.get(key,Decimal(0)))
            value['available_qty']=str(amount);left[key]=left.get(key,Decimal(0))-amount
        result.append(value)
    return result
def remaining_parts(parts, delivered):
    left=max(Decimal(0),qty(delivered));result=[]
    for part in parts:
        amount=positive(part['stock_qty']);used=min(amount,left);left-=used
        if amount>used:result.append({**part,'stock_qty':str(amount-used)})
    return result
def assert_groups(expected, actual):
    got=defaultdict(lambda:Decimal(0))
    for part in actual:got[str(part['order_row'])]+=positive(part['stock_qty'])
    if dict(got)!={str(k):positive(v) for k,v in expected.items()}:raise ValueError('Stock quantity or row ownership differs.')
def assert_return(original, returned, requested):
    if positive(requested)+max(Decimal(0),qty(returned))>positive(original):raise ValueError('Return exceeds unreturned original quantity.')
