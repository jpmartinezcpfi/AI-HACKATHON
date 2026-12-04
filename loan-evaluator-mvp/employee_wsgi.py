"""Entry point for the Employee Portal (Tuni). Runs on port 5001, beside the HR Portal on 5000:
    .venv\\Scripts\\python -m flask --app employee_wsgi run --debug --port 5001
"""
from employee_app import create_app

app = create_app()

if __name__ == "__main__":
    app.run(debug=True, port=5001)
