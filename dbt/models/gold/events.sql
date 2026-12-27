-- Signal events aligned to the trading calendar.
-- event_session = the first session whose close (17:05 Warsaw) is after known_at.
-- market is the stock's market as of event_date (a company that later graduated from NC to
-- GPW keeps market = 'NC' on its earlier events, so historical costs stay point-in-time).
with ev as (
    select
        r.report_id, r.signal_type, r.subtype, r.isin, r.market, r.ticker, r.issuer_name,
        r.title, r.published_at, r.known_at, r.insider_side, r.insider_role,
        r.insider_value, r.insider_currency, r.source_url,
        (
            select min(s.trade_date) from {{ ref('sessions') }} s
            where timezone('Europe/Warsaw', r.known_at) < (s.trade_date + interval 17 hour + interval 5 minute)
        ) as event_date
    from {{ ref('reports') }} r
    where r.signal_type in ('insider_tx', 'holder_threshold', 'inside_info')
)
select
    e.report_id, e.signal_type, e.subtype, e.isin,
    coalesce(
        (
            select p.market from {{ ref('prices_daily') }} p
            where p.isin = e.isin and p.trade_date <= e.event_date
            order by p.trade_date desc
            limit 1
        ),
        e.market
    ) as market,
    e.ticker, e.issuer_name, e.title, e.published_at, e.known_at,
    e.insider_side, e.insider_role, e.insider_value, e.insider_currency, e.source_url, e.event_date
from ev e
