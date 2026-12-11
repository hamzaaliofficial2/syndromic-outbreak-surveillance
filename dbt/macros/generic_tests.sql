{#- Small generic tests so the project needs no packages (dbt deps) to run offline. -#}
{% test expression_is_true(model, column_name, expression) %}
    select * from {{ model }} where not ({{ expression }})
{% endtest %}

{% test unique_combination(model, columns) %}
    select {{ columns | join(', ') }}, count(*) as n
    from {{ model }}
    group by {{ columns | join(', ') }}
    having count(*) > 1
{% endtest %}
