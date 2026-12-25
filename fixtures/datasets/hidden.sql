CREATE TABLE employees (id INTEGER PRIMARY KEY, name TEXT NOT NULL, department TEXT NOT NULL, salary INTEGER NOT NULL);
CREATE TABLE sales (id INTEGER PRIMARY KEY, rep TEXT NOT NULL, sale_date TEXT NOT NULL, amount INTEGER NOT NULL);
CREATE TABLE logins (user_id INTEGER NOT NULL, login_date TEXT NOT NULL, PRIMARY KEY (user_id, login_date));

INSERT INTO employees (name, department, salary) VALUES
  ('Ines', 'Ops', 90), ('Jai', 'Ops', 90), ('Kim', 'Ops', 90), ('Lev', 'Ops', 80),
  ('Mo', 'Ops', 70), ('Nia', 'QA', 95), ('Oto', 'QA', 85), ('Pia', 'Legal', 85);

INSERT INTO sales (rep, sale_date, amount) VALUES
  ('Zed', '2025-12-30', 5), ('Zed', '2026-01-01', 15), ('Yara', '2026-01-04', 40),
  ('Yara', '2026-01-02', 60), ('Xan', '2026-01-08', 25);

INSERT INTO logins (user_id, login_date) VALUES
  (7, '2025-12-31'), (7, '2026-01-01'), (7, '2026-01-04'),
  (8, '2026-01-10'), (9, '2026-04-02'), (9, '2026-04-01'), (9, '2026-04-04');
-- A user whose date falls between another user's logins: exposes a missing per-user split.
INSERT INTO logins (user_id, login_date) VALUES (6, '2026-01-02');
-- Shares a date with user 7's streak: exposes row numbers that run across users.
INSERT INTO logins (user_id, login_date) VALUES (8, '2025-12-31');
-- Gives Legal a median of 82.5: exposes integer division.
INSERT INTO employees (name, department, salary) VALUES ('Quin', 'Legal', 80);
