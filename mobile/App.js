import React, { useEffect, useState } from 'react';
import { SafeAreaView, ScrollView, View, Text, TextInput, Pressable, StyleSheet, RefreshControl, ActivityIndicator, Linking } from 'react-native';
import { StatusBar } from 'expo-status-bar';
import * as SecureStore from 'expo-secure-store';

const API = (process.env.EXPO_PUBLIC_API_URL || 'https://tradebot-api-production-d93658ed.up.railway.app').replace(/\/$/, '');
const money = n => '$' + Number(n || 0).toFixed(2);

export default function App() {
  const [token, setToken] = useState(null);
  const [ready, setReady] = useState(false);
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [telegramCode, setTelegramCode] = useState('');
  const [registerMode, setRegisterMode] = useState(false);
  const [dash, setDash] = useState(null);
  const [pairs, setPairs] = useState([]);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    SecureStore.getItemAsync('access_token').then(async saved => {
      if (saved) {
        setToken(saved);
        await load(saved);
      }
      setReady(true);
    }).catch(() => setReady(true));
  }, []);

  async function load(authToken = token) {
    if (!authToken) return;
    try {
      const headers = { Authorization: 'Bearer ' + authToken };
      const [dashboardResponse, marketResponse] = await Promise.all([
        fetch(API + '/dashboard', { headers }),
        fetch(API + '/market')
      ]);
      if (dashboardResponse.status === 401) {
        await SecureStore.deleteItemAsync('access_token');
        setToken(null);
        setDash(null);
        setError('Сессия истекла. Войдите снова.');
        return;
      }
      const d = await dashboardResponse.json();
      const m = await marketResponse.json();
      if (!dashboardResponse.ok) throw new Error(d.detail || 'Ошибка загрузки портфеля');
      setDash(d);
      setPairs(m.pairs || []);
      setError(m.error || '');
    } catch (e) {
      setError(e.message || 'Не удалось подключиться к API');
    }
  }

  async function authenticate() {
    setBusy(true); setError('');
    try {
      const response = await fetch(API + (registerMode ? '/auth/register' : '/auth/login'), {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ email: email.trim(), password })
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail || 'Не удалось войти');
      await SecureStore.setItemAsync('access_token', data.access_token);
      setToken(data.access_token);
      setPassword('');
      await load(data.access_token);
    } catch (e) {
      setError(e.message || 'Ошибка авторизации');
    } finally { setBusy(false); }
  }

  async function action(path) {
    if (!token) return;
    setBusy(true); setError('');
    try {
      const response = await fetch(API + path, { method: 'POST', headers: { Authorization: 'Bearer ' + token } });
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail || 'Ошибка управления ботом');
      await load(token);
    } catch (e) { setError(e.message || 'Ошибка запроса'); }
    finally { setBusy(false); }
  }

  async function telegramLogin() {
    setBusy(true); setError('');
    try {
      const response = await fetch(API + '/auth/telegram/exchange', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ code: telegramCode.trim() }) });
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail || 'Неверный код Telegram');
      await SecureStore.setItemAsync('access_token', data.access_token);
      setToken(data.access_token); setTelegramCode(''); await load(data.access_token);
    } catch (e) { setError(e.message || 'Ошибка входа через Telegram'); }
    finally { setBusy(false); }
  }

  async function linkTelegram() {
    setBusy(true); setError('');
    try {
      const response = await fetch(API + '/telegram/link-code', { method: 'POST', headers: { Authorization: 'Bearer ' + token } });
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail || 'Не удалось создать код привязки');
      await Linking.openURL(data.bot_url);
    } catch (e) { setError(e.message || 'Ошибка привязки Telegram'); }
    finally { setBusy(false); }
  }

  async function logout() {
    await SecureStore.deleteItemAsync('access_token');
    setToken(null); setDash(null); setPairs([]); setPassword(''); setError('');
  }

  if (!ready) return <SafeAreaView style={s.safe}><ActivityIndicator color="#b6f36b" style={{marginTop:80}} /></SafeAreaView>;

  if (!token) return (
    <SafeAreaView style={s.safe}>
      <StatusBar style="light" />
      <View style={s.authWrap}>
        <Text style={s.kicker}>SOLANA • PAPER TRADING</Text>
        <Text style={s.title}>Meme Trader</Text>
        <Text style={s.authTitle}>{registerMode ? 'Создать аккаунт' : 'Вход в аккаунт'}</Text>
        <Text style={s.muted}>Ваш персональный демо-портфель на $50</Text>
        <TextInput value={email} onChangeText={setEmail} placeholder="Email" placeholderTextColor="#657381" autoCapitalize="none" keyboardType="email-address" style={s.input} />
        <TextInput value={password} onChangeText={setPassword} placeholder={registerMode ? 'Пароль (от 12 символов)' : 'Пароль'} placeholderTextColor="#657381" secureTextEntry style={s.input} />
        <Pressable disabled={busy || !email || !password} onPress={authenticate} style={[s.btn, (busy || !email || !password) && s.disabled]}>
          <Text style={s.btnText}>{busy ? 'Подождите…' : registerMode ? 'Зарегистрироваться' : 'Войти'}</Text>
        </Pressable>
        {!registerMode ? <><TextInput value={telegramCode} onChangeText={setTelegramCode} placeholder="Код входа из Telegram /login" placeholderTextColor="#657381" autoCapitalize="none" style={s.input} /><Pressable disabled={busy || telegramCode.trim().length < 6} onPress={telegramLogin} style={[s.btn,s.secondary]}><Text style={s.btnText}>Войти через Telegram</Text></Pressable></> : null}
        <Pressable onPress={() => {setRegisterMode(!registerMode);setError('')}} style={s.switch}>
          <Text style={s.switchText}>{registerMode ? 'Уже есть аккаунт? Войти' : 'Нет аккаунта? Создать'}</Text>
        </Pressable>
        {error ? <Text style={s.error}>{error}</Text> : null}
        <Text style={s.footer}>Ключи кошелька и seed-фразы не требуются. Реальная торговля отключена.</Text>
      </View>
    </SafeAreaView>
  );

  return (
    <SafeAreaView style={s.safe}>
      <StatusBar style="light" />
      <ScrollView contentContainerStyle={s.wrap} refreshControl={<RefreshControl refreshing={false} onRefresh={() => load(token)} tintColor="#b6f36b" />}>
        <View style={s.topRow}>
          <View><Text style={s.kicker}>SOLANA • PAPER TRADING</Text><Text style={s.title}>Meme Trader</Text></View>
          <Pressable onPress={logout}><Text style={s.logout}>Выйти</Text></Pressable>
        </View>
        <View style={s.hero}>
          <Text style={s.label}>Виртуальный капитал</Text>
          <Text style={s.balance}>{money(dash?.equity_usd ?? 50)}</Text>
          <Text style={s.change}>PnL {money(dash?.pnl_usd)} ({dash?.pnl_pct ?? 0}%)</Text>
          <Text style={s.note}>Реальные сделки и переводы отключены</Text>
        </View>
        <Pressable disabled={busy} onPress={linkTelegram} style={[s.btn,s.secondary]}><Text style={s.btnText}>Привязать Telegram</Text></Pressable>
        <View style={s.row}><Text style={s.section}>Бот: {dash?.bot_running ? 'работает' : 'остановлен'}</Text><Text style={s.muted}>Позиций {dash?.positions?.length || 0}/3</Text></View>
        <View style={s.actions}>
          <Pressable disabled={busy} onPress={() => action('/bot/start')} style={s.btn}><Text style={s.btnText}>▶ Запустить</Text></Pressable>
          <Pressable disabled={busy} onPress={() => action('/bot/stop')} style={[s.btn,s.secondary]}><Text style={s.btnText}>■ Стоп</Text></Pressable>
        </View>
        <Text style={s.section}>Новые токены Solana</Text>
        {pairs.slice(0,15).map(p => <View key={p.address} style={s.item}><View style={{flex:1}}><Text style={s.symbol}>{p.symbol} · {p.name}</Text><Text style={s.muted}>Composite score {p.score} · Liquidity {money(p.liquidity_usd)}</Text><Text style={s.muted}>{p.token_age_hours == null ? "Age unknown" : "Age " + p.token_age_hours.toFixed(1) + "h"} · 24h {Number(p.change_24h_pct || 0).toFixed(1)}%</Text>{p.risk_flags?.length ? <Text style={s.error}>{p.risk_flags.slice(0,2).join(" · ")}</Text> : null}</View><Text style={s.price}>{money(p.price_usd)}</Text></View>)}
        <Text style={s.section}>Открытые позиции</Text>
        {(dash?.positions || []).map(p => <View key={p.address} style={s.item}><View style={{flex:1}}><Text style={s.symbol}>{p.symbol}</Text><Text style={s.muted}>Вход {money(p.entry_price)}</Text></View><Text style={s.price}>{money(p.current_price * p.quantity)}</Text></View>)}
        <Text style={s.section}>История событий</Text>
        {(dash?.recent_events || []).map(e => <View key={e.id} style={s.item}><Text style={s.muted}>{e.message}</Text></View>)}
        {error ? <Text style={s.error}>{error}</Text> : null}
        <Text style={s.footer}>Симулятор. Рыночные данные могут быть неполными; Composite Score — эвристическая оценка, а не гарантия безопасности токена или прибыли.</Text>
      </ScrollView>
    </SafeAreaView>
  );
}

const s = StyleSheet.create({
  safe:{flex:1,backgroundColor:'#090d12'}, wrap:{padding:20,paddingBottom:40},
  authWrap:{padding:24,flex:1,justifyContent:'center'}, topRow:{flexDirection:'row',justifyContent:'space-between',alignItems:'center'},
  kicker:{color:'#82909e',fontSize:11,fontWeight:'700'}, title:{color:'#f4f7fa',fontSize:30,fontWeight:'800',marginBottom:20},
  authTitle:{color:'#f4f7fa',fontSize:22,fontWeight:'800',marginTop:20}, muted:{color:'#82909e'},
  input:{backgroundColor:'#131b24',borderRadius:12,padding:15,color:'#fff',marginTop:14,borderWidth:1,borderColor:'#263342'},
  btn:{flex:1,backgroundColor:'#b6f36b',padding:15,borderRadius:12,alignItems:'center',marginTop:14},
  disabled:{opacity:0.5}, btnText:{fontWeight:'800',color:'#101710'}, switch:{alignItems:'center',padding:16},
  switchText:{color:'#b6f36b',fontWeight:'700'}, logout:{color:'#b6f36b',fontWeight:'700'},
  hero:{backgroundColor:'#131b24',padding:20,borderRadius:18,marginBottom:20,marginTop:10},
  label:{color:'#82909e'}, balance:{color:'#fff',fontSize:42,fontWeight:'800'}, change:{color:'#b6f36b',marginTop:6},
  note:{color:'#82909e',marginTop:10}, row:{flexDirection:'row',justifyContent:'space-between',alignItems:'center'},
  section:{color:'#f4f7fa',fontSize:18,fontWeight:'700',marginTop:20,marginBottom:12},
  actions:{flexDirection:'row',gap:10}, secondary:{backgroundColor:'#263342'},
  item:{backgroundColor:'#111922',padding:14,borderRadius:12,marginBottom:8,flexDirection:'row',justifyContent:'space-between'},
  symbol:{color:'#f4f7fa',fontWeight:'700'}, price:{color:'#f4f7fa'}, error:{color:'#ff7777',marginTop:15},
  footer:{color:'#657381',fontSize:11,textAlign:'center',marginTop:25}
});
