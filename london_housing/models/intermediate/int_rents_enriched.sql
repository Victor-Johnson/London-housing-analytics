with source as (
    select * from {{ ref('stg_rents') }}
),

filtered as (
    select * from source
    where district is not null
    and rental_price is not null
),

with_trend as (
    select
        *,

        -- Only compare with the calendar month before, never across a gap.
        case
            when lag(time_period) over district_months = time_period - interval 1 month
            then lag(rental_price) over district_months
        end as prev_month_rental_price

    from filtered
    window district_months as (partition by district order by time_period)
)

select
    *,
    round((rental_price - prev_month_rental_price)
        / nullif(prev_month_rental_price, 0) * 100, 2) as mom_change_pct
from with_trend
