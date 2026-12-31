import { NestFactory, Reflector } from '@nestjs/core';
import { AppModule } from './app.module';
import 'dotenv';
import { execSync } from 'child_process';
import { ClassSerializerInterceptor, Logger } from '@nestjs/common';
import {
  DocumentBuilder,
  SwaggerDocumentOptions,
  SwaggerModule,
} from '@nestjs/swagger';
import * as fs from 'fs';
import { NestExpressApplication } from '@nestjs/platform-express';
import type { Request, Response } from 'express';

function getAllowedCorsOrigin() {
  const configuredOrigins = (process.env.CORS_ORIGINS ?? '')
    .split(',')
    .map((origin) => origin.trim())
    .filter(Boolean);

  return configuredOrigins;
}

function isLoopbackOrigin(origin: string) {
  try {
    const parsed = new URL(origin);
    return ['localhost', '127.0.0.1', '[::1]'].includes(parsed.hostname);
  } catch (error) {
    Logger.error(`loobackOrginError: ${error}`);
    return false;
  }
}

function getCommitHash(): string | null {
  try {
    return execSync('git rev-parse HEAD', { encoding: 'utf8' }).trim();
  } catch (error) {
    Logger.error(`getCommitHashError: ${error}`);
    return null;
  }
}

function formatRejectionReason(reason: unknown): string {
  if (reason instanceof Error) {
    return reason.stack ?? reason.message;
  }
  if (typeof reason === 'string') {
    return reason;
  }
  if (
    typeof reason === 'number' ||
    typeof reason === 'boolean' ||
    typeof reason === 'bigint'
  ) {
    return `${reason}`;
  }
  if (reason === null) {
    return 'null';
  }
  if (reason === undefined) {
    return 'undefined';
  }
  try {
    return JSON.stringify(reason) ?? '[Unserializable Object]';
  } catch {
    return '[Unserializable Object]';
  }
}

async function bootstrap() {
  // Add uncaught exception handlers to prevent crashes
  process.on('uncaughtException', (error) => {
    Logger.error('Uncaught Exception', error.stack, 'Bootstrap');
    // Don't exit immediately, let the app try to recover
  });

  process.on('unhandledRejection', (reason) => {
    Logger.error(
      'Unhandled Rejection',
      formatRejectionReason(reason),
      'Bootstrap',
    );
    // Don't exit immediately, let the app try to recover
  });

  const app = await NestFactory.create<NestExpressApplication>(AppModule);
  const operationIdCounts = new Map<string, number>();
  const options: SwaggerDocumentOptions = {
    operationIdFactory: (_: string, methodKey: string) => {
      const baseId = methodKey;
      const nextCount = (operationIdCounts.get(baseId) ?? 0) + 1;
      operationIdCounts.set(baseId, nextCount);
      return nextCount === 1 ? baseId : `${baseId}${nextCount}`;
    },
  };

  app.useBodyParser('json', { limit: '1mb' });

  app.enableCors({
    origin: (requestOrigin, callback) => {
      if (!requestOrigin) {
        callback(null, true);
        return;
      }

      const allowedOrigins = getAllowedCorsOrigin();
      if (
        allowedOrigins.includes(requestOrigin) ||
        isLoopbackOrigin(requestOrigin)
      ) {
        callback(null, true);
        return;
      }

      callback(null, false);
    },
    credentials: true,
    methods: 'GET,HEAD,PUT,PATCH,POST,DELETE,OPTIONS',
    allowedHeaders: 'Content-Type, Accept, Authorization',
  });

  const config = new DocumentBuilder()
    .addServer('http://localhost:4002', 'Local Ingestion Server')
    .setTitle('OpenRec Ingestion-Server')
    .setVersion('1.0')
    .build();

  const document = SwaggerModule.createDocument(app, config, options);
  if (process.env.GENERATE_DOCS === 'true') {
    fs.writeFileSync('./swagger-spec.json', JSON.stringify(document));
  }
  SwaggerModule.setup('docs', app, document);

  app
    .getHttpAdapter()
    .getInstance()
    .get('/openapi.json', (_request: Request, res: Response) => {
      res.type('application/json').send(JSON.stringify(document));
    });
  app.setGlobalPrefix('api', {
    exclude: ['docs', 'openapi.json'],
  });
  app.useGlobalInterceptors(
    new ClassSerializerInterceptor(app.get(Reflector), {
      enableCircularCheck: true,
      excludePrefixes: ['__', '$'],
    }),
  );

  await app.listen(Number.parseInt(process.env.PORT ?? '4002'));

  const commitHash = getCommitHash();
  if (commitHash) {
    Logger.log(`Server running on ${process.env.PORT} | Commit: ${commitHash}`);
  } else {
    Logger.log(`Server running on ${process.env.PORT}`);
  }
}
void bootstrap();
