
from django.db import connection

output_file = "HOA_Hub_ERD.txt"

with open(output_file, "w", encoding="utf-8") as f:
    with connection.cursor() as cursor:

        tables = connection.introspection.table_names(cursor)

        for table in tables:
            f.write(f"\nTABLE: {table}\n")
            f.write("-" * 50 + "\n")

            description = connection.introspection.get_table_description(
                cursor, table
            )

            constraints = connection.introspection.get_constraints(
                cursor, table
            )

            relationships = []

            for column in description:
                name = column.name
                field_type = column.type_code
                keys = []

                for details in constraints.values():
                    if name in details.get("columns", []):
                        if details.get("primary_key"):
                            keys.append("PK")

                        if details.get("foreign_key"):
                            ref_table, ref_column = details["foreign_key"]
                            keys.append(
                                f"FK -> {ref_table}.{ref_column}"
                            )

                            relationships.append(
                                f"  {table}.{name} -> "
                                f"{ref_table}.{ref_column}"
                            )

                key_text = f" [{' | '.join(keys)}]" if keys else ""

                f.write(
                    f"  {name} ({field_type}){key_text}\n"
                )

            f.write("\nRELATIONSHIPS:\n")

            if relationships:
                for relation in relationships:
                    f.write(relation + "\n")
            else:
                f.write("  None\n")

            f.write("\n")

print("ERD exported successfully!")
print(f"Total tables: {len(tables)}")
print(f"File created: {output_file}")
