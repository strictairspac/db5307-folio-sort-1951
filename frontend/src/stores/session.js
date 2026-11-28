export const state = {session: JSON.parse(sessionStorage.getItem('demo-session') || 'null'), spec:null,
                      cases:[], runs:[], evidence:[], audit:[], shelves:null, draft:null,
                      reserveEvidence:null};

export function setSession(session) {
  state.session = session;
  state.spec = null;
  state.draft = null;
  state.reserveEvidence = null;
  if (session) sessionStorage.setItem('demo-session', JSON.stringify(session));
  else sessionStorage.removeItem('demo-session');
}
