{#
  Use the custom schema (di, lake) literally instead of dbt's default
  "<target_schema>_<custom_schema>" prefixing — we want ods/di/lake as
  clean sibling schemas in warehouse.duckdb, matching CLAUDE.md's naming.
#}
{% macro generate_schema_name(custom_schema_name, node) -%}
    {%- if custom_schema_name is none -%}
        {{ target.schema }}
    {%- else -%}
        {{ custom_schema_name | trim }}
    {%- endif -%}
{%- endmacro %}
