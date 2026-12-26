-- Complete daily calendar, so days and months without sales still exist.
with bounds as (
    select
        date_trunc('year', min(date_of_transfer)) as first_day,
        date_trunc('year', max(date_of_transfer)) + interval 1 year - interval 1 day as last_day
    from {{ ref('stg_transactions') }}
),

days as (
    select cast(unnest(generate_series(
        cast(first_day as timestamp), cast(last_day as timestamp), interval 1 day)) as date) as date_day
    from bounds
)

select
    date_day,
    cast(date_trunc('month', date_day) as date) as month_start,
    extract(year from date_day) as year,
    extract(quarter from date_day) as quarter,
    extract(month from date_day) as month_num,
    monthname(date_day) as month_name,
    case
        when extract(month from date_day) in (12, 1, 2) then 'winter'
        when extract(month from date_day) in (3, 4, 5) then 'spring'
        when extract(month from date_day) in (6, 7, 8) then 'summer'
        else 'autumn'
    end as season
from days
order by date_day
