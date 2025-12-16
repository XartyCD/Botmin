# syntax=docker/dockerfile:1.6

FROM golang:1.22 AS builder
WORKDIR /app
ENV GOTOOLCHAIN=auto

COPY go.mod go.sum ./
RUN go mod download

COPY . .
RUN CGO_ENABLED=0 GOOS=linux GOARCH=amd64 go build -o signal-server ./cmd/signal-server

FROM gcr.io/distroless/base-debian12
WORKDIR /app

COPY --from=builder /app/signal-server /app/signal-server

EXPOSE 8080
ENV SIGNAL_ADDR=:8080

ENTRYPOINT ["/app/signal-server"]
