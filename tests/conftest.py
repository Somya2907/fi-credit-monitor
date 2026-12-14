import os

# Tests never send traces: .env may switch LangSmith tracing on, and load_dotenv
# does not override variables that are already set.
os.environ["LANGSMITH_TRACING"] = "false"
