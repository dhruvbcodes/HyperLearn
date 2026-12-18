CREATE TABLE employees (id INTEGER PRIMARY KEY, name TEXT NOT NULL, department TEXT NOT NULL, salary INTEGER NOT NULL);
CREATE TABLE sales (id INTEGER PRIMARY KEY, rep TEXT NOT NULL, sale_date TEXT NOT NULL, amount INTEGER NOT NULL);
CREATE TABLE logins (user_id INTEGER NOT NULL, login_date TEXT NOT NULL, PRIMARY KEY (user_id, login_date));

INSERT INTO employees (name, department, salary) VALUES
  ('Asha', 'Data', 150), ('Ben', 'Data', 150), ('Cara', 'Data', 130), ('Dev', 'Data', 110),
  ('Elin', 'Web', 140), ('Femi', 'Web', 120), ('Gus', 'Web', 120), ('Hana', 'Web', 100);

INSERT INTO sales (rep, sale_date, amount) VALUES
  ('Mira', '2026-01-02', 50), ('Mira', '2026-01-05', 20), ('Mira', '2026-01-09', 70),
  ('Omar', '2026-01-01', 90), ('Omar', '2026-01-03', 10);

INSERT INTO logins (user_id, login_date) VALUES
  (1, '2026-02-01'), (1, '2026-02-02'), (1, '2026-02-03'), (1, '2026-02-07'), (1, '2026-02-08'),
  (2, '2026-02-27'), (2, '2026-02-28'), (2, '2026-03-01'), (2, '2026-03-05');
