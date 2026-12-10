import { defineStore } from 'pinia'

export const useAuthStore = defineStore('auth', {
  state: () => ({
    token: localStorage.getItem('token') || '',
    username: localStorage.getItem('username') || '',
    displayName: localStorage.getItem('displayName') || '',
    roles: JSON.parse(localStorage.getItem('roles') || '[]'),
  }),
  getters: {
    isAdmin: (s) => s.roles.includes('admin'),
    isLoggedIn: (s) => !!s.token,
  },
  actions: {
    setSession({ access_token, username, display_name, roles }) {
      this.token = access_token
      this.username = username
      this.displayName = display_name
      this.roles = roles
      localStorage.setItem('token', access_token)
      localStorage.setItem('username', username)
      localStorage.setItem('displayName', display_name)
      localStorage.setItem('roles', JSON.stringify(roles))
    },
    logout() {
      this.token = ''
      this.username = ''
      this.displayName = ''
      this.roles = []
      localStorage.removeItem('token')
      localStorage.removeItem('username')
      localStorage.removeItem('displayName')
      localStorage.removeItem('roles')
    },
  },
})
