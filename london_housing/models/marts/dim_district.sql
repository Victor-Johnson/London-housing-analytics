-- One row per district, so facts can join on district without duplicating rows.
with sales as (
    select * from {{ ref('stg_transactions') }}
    where district is not null
),

districts as (
    select
        district,
        -- Some districts changed county; keep the one on the latest sale.
        arg_max(county, date_of_transfer) as county,
        min(date_of_transfer) as first_sale_date,
        max(date_of_transfer) as last_sale_date
    from sales
    group by district
),

-- ONS rents carry the official area code and region, already mapped to
-- Land Registry district names. Abolished districts have no ONS row.
ons_areas as (
    select
        district,
        arg_max(area_code, time_period) as area_code,
        arg_max(region_name, time_period) as region_name
    from {{ ref('stg_rents') }}
    group by district
)

select
    districts.district,
    ons_areas.area_code,
    districts.county,
    ons_areas.region_name,
    districts.first_sale_date,
    districts.last_sale_date
from districts
left join ons_areas using (district)
order by districts.district
