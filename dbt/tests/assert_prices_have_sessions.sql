-- Gate: every session with share prices must have a WIG benchmark row in sessions.
-- Otherwise adjusted_prices left-joins a null session_idx, silently nulling exch_factor
-- and adj_ret for the entire session.
-- Rows returned = failures.
select p.trade_date, p.market, count(*) as rows_without_session
from {{ ref('prices_daily') }} p
left join {{ ref('sessions') }} s using (trade_date)
where s.trade_date is null
group by p.trade_date, p.market
