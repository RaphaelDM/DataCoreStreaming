FROM flink:1.20.2-scala_2.12-java17
USER root
ARG KAFKA_CONNECTOR=3.4.0-1.20
ARG JDBC_CONNECTOR=3.3.0-1.20
ARG POSTGRES_DRIVER=42.7.5
ADD https://repo.maven.apache.org/maven2/org/apache/flink/flink-sql-connector-kafka/${KAFKA_CONNECTOR}/flink-sql-connector-kafka-${KAFKA_CONNECTOR}.jar /opt/flink/lib/flink-sql-connector-kafka.jar
ADD https://repo.maven.apache.org/maven2/org/apache/flink/flink-connector-jdbc/${JDBC_CONNECTOR}/flink-connector-jdbc-${JDBC_CONNECTOR}.jar /opt/flink/lib/flink-connector-jdbc.jar
ADD https://repo.maven.apache.org/maven2/org/postgresql/postgresql/${POSTGRES_DRIVER}/postgresql-${POSTGRES_DRIVER}.jar /opt/flink/lib/postgresql.jar
USER flink
