# Development image: Vite dev server with hot reload (source is bind-mounted by compose).
FROM node:20.19-alpine
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci
COPY . .
EXPOSE 5173
CMD ["npm", "run", "dev"]
