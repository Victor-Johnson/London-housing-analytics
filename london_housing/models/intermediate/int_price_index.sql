with source as (
    select * from {{ ref('stg_transactions') }}
),

filtered as (
    select * from source
    where is_non_market_transfer = false
    and postcode_quality_flag = 'valid'
),

monthly_prices as (
    select
        date_trunc('month', date_of_transfer) as transfer_month,
        district,
        county,
        count(*) as transaction_count,
        avg(price) as avg_price,
        median(price) as median_price,
        min(price) as min_price,
        max(price) as max_price
    from filtered
    group by
        date_trunc('month', date_of_transfer),
        district,
        county
),

-- lag() returns the previous row, which is not always the previous month:
-- a district with no sales in a month has no row for it.
with_previous as (
    select
        *,
        case
            when lag(transfer_month) over district_months = transfer_month - interval 1 month
            then lag(median_price) over district_months
        end as prev_month_median_price,
        case
            when lag(transfer_month) over district_months = transfer_month - interval 1 month
            then lag(transaction_count) over district_months
        end as prev_month_transaction_count,

        sum(avg_price * transaction_count) over last_3_months
            / sum(transaction_count) over last_3_months as rolling_3m_avg_price,

        -- Sales are registered late, so the newest months are incomplete.
        transfer_month > max(transfer_month) over ()
            - interval 1 month * {{ var('provisional_months') }} as is_provisional
    from monthly_prices
    window
        district_months as (
            partition by district, county
            order by transfer_month
        ),
        last_3_months as (
            partition by district, county
            order by transfer_month
            range between interval 2 months preceding and current row
        )
),

with_index as (
    select
        *,
        case
            when transaction_count >= {{ var('min_monthly_sales') }}
             and prev_month_transaction_count >= {{ var('min_monthly_sales') }}
            then round((median_price - prev_month_median_price)
                / nullif(prev_month_median_price, 0) * 100, 2)
        end as mom_change_pct
    from with_previous
)

select * from with_index
