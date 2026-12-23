import {DurableObject} from 'cloudflare:workers';
import app from './worker.mjs';

// Cloudflare's free plan stops a Worker after 10 ms of CPU and a Durable Object after 30 s,
// so the Worker only passes work on and one object does all of it.
export class Collector extends DurableObject {
  fetch(request) {
    return app.fetch(request, this.env);
  }

  tick(event) {
    return app.scheduled(event, this.env);
  }
}

export class PageStore extends DurableObject {
  constructor(ctx, env) {
    super(ctx, env);
    ctx.storage.sql.exec('CREATE TABLE IF NOT EXISTS pages(hash TEXT PRIMARY KEY, data BLOB NOT NULL)');
  }

  put(hash, data) {
    this.ctx.storage.sql.exec('INSERT OR REPLACE INTO pages(hash, data) VALUES (?, ?)', hash, data);
  }

  get(hash) {
    return this.ctx.storage.sql.exec('SELECT data FROM pages WHERE hash=?', hash).toArray()[0]?.data ?? null;
  }
}

const collector = env => env.COLLECTOR.getByName('collector', {locationHint: 'enam'});

export default {
  fetch: (request, env) => collector(env).fetch(request),
  scheduled: ({cron, scheduledTime}, env) => collector(env).tick({cron, scheduledTime}),
};
