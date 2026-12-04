# Workspace Instructions

- This is a Python FastAPI microservices assessment project.
- Preserve one codebase and container per service; do not introduce a shared database.
- Every service must expose `GET /health` and structured JSON errors.
- Azure OpenAI is mandatory for chat and embeddings; Azure Blob is mandatory for source documents.
- Never commit secrets or Azure keys; use environment variables.
