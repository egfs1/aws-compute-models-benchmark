# Imagem fixada pelo digest (indice multi-arquitetura de node:24-alpine, lido do Docker Hub em 2026-11-03).
FROM node:24-alpine@sha256:8a32c8cf649a49915a66e81e7a609223c708d0adabf288ee3f4077d765542f85

WORKDIR /app
COPY package.json ./
COPY src ./src

ENV NODE_ENV=production PORT=8080
USER node
EXPOSE 8080
CMD ["node", "src/server.mjs"]
