
from django.db import connection
from pathlib import Path

report = []

with connection.cursor() as cursor:
    tables = connection.introspection.table_names(cursor)

    for table in tables:
        report.append(f"\nTABLE: {table}")
        report.append("-" * 50)

        columns = connection.introspection.get_table_description(
            cursor, table
        )
        constraints = connection.introspection.get_constraints(
            cursor, table
        )

        for column in columns:
            name = column.name
            field_type = connection.introspection.get_field_type(
                column.type_code, column
            )

            keys = []

            for constraint in constraints.values():
                if name not in constraint.get("columns", []):
                    continue

                if constraint.get("primary_key"):
                    keys.append("PK")

                if constraint.get("foreign_key"):
                    ref_table, ref_column = constraint["foreign_key"]
                    keys.append(f"FK -> {ref_table}.{ref_column}")

            key_text = f" [{', '.join(keys)}]" if keys else ""
            report.append(f"  {name} ({field_type}){key_text}")

        report.append("\nRELATIONSHIPS:")

        for constraint in constraints.values():
            if constraint.get("foreign_key"):
                ref_table, ref_column = constraint["foreign_key"]
                for column_name in constraint.get("columns", []):
                    report.append(
                        f"  {table}.{column_name} -> "
                        f"{ref_table}.{ref_column}"
                    )

output = Path("erd_database_report.txt")
output.write_text("\n".join(report), encoding="utf-8")

print(f"Report saved: {output.resolve()}")
print(f"Total tables: {len(tables)}")
