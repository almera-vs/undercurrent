-- Gate: every NewConnect session must carry positive reference prices.
-- If a column rename or format shift nulls out reference, assert_nc_reference_matches_change
-- would otherwise test zero rows and pass silently.
-- Rows returned = failures.
select trade_date, count(*) as total_rows
from {{ ref('prices_daily') }}
where market = 'NC'
group by trade_date
having sum(case when reference > 0 then 1 else 0 end) = 0
