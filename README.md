# HOA Hub - Web-based HOA Management System

A Django-based Homeowners Association management system with role-based access for Admins and Members.

---

## Requirements

Before you begin, make sure you have the following installed:

- [Laragon](https://laragon.org/download/) - provides Apache and MySQL
- [Python 3.11+](https://www.python.org/downloads/)

---

## Setup Instructions

### 1. Extract the project

Extract the zip file into your Laragon www folder:

    C:\laragon\www
### 2. Create the .env file

Inside the project root folder, create a new file named .env and paste the following:

    SECRET_KEY=replace-this-with-any-random-string
    DEBUG=True
    ALLOWED_HOSTS=localhost,127.0.0.1
    DB_NAME=hoahub
    DB_USER=root
    DB_PASSWORD=
    DB_HOST=127.0.0.1
    DB_PORT=3306

If your MySQL has a password, fill in DB_PASSWORD=yourpassword.

### 3. Create the database

1. Start Laragon
2. Open phpMyAdmin (or HeidiSQL from the Laragon menu)
3. Create a new database named: hoahub

### 4. Install Python dependencies

Open a terminal inside the project folder and run:

    pip install -r requirements.txt

### 5. Run database migrations

    python manage.py migrate

This creates all the required tables in your hoahub database automatically.

### 6. Create an admin account

    python manage.py create_admin

Follow the prompts to set a username, email, and password. This command correctly sets the HOA Admin role — do **not** use `createsuperuser`, which leaves the role as Homeowner.

### 7. Start the development server

    python manage.py runserver

### 8. Open the app

Go to your browser and visit:

    http://localhost:8000

---

## Default Roles

- Admin  : Full management - users, payments, bookings, violations, announcements
- Member : Submit requests, view dues, book amenities, manage profile

New registrations require Admin approval before the account is active.

---

## Troubleshooting

mysqlclient install fails
  Install the MySQL client libraries first. On Windows, Laragon includes these.
  Make sure Laragon is running before installing.

No module named decouple
  Run: pip install -r requirements.txt

Database connection error
  - Make sure Laragon is running
  - Confirm the hoahub database exists in phpMyAdmin
  - Check that DB_USER and DB_PASSWORD in .env match your MySQL credentials

Port 8000 already in use
  Run on a different port: python manage.py runserver 8080
  Then visit: http://localhost:8080
