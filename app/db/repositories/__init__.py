"""Repository functions: the only place SQL runs.

The backend's database connection bypasses Row Level Security, so these functions enforce
ownership themselves. The pattern every repository module follows:

- Take an open connection from Database.connection() as the first argument.
- Take the verified user id as a keyword-only ``user_id: UUID`` and filter by it (or by
  is_demo for reads of the shared demo data). Never take a user id from request data.
- Use parameterised SQL only (%s placeholders); never build SQL from strings.
- Return Pydantic models or plain values, never cursors or raw rows.
"""
